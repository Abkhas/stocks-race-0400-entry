#!/usr/bin/env python3
"""Mover-rider bot for the make.fun stocks race (stocks-race-24h-20261201-0400).

Idea, in plain terms
--------------------
On the dev window every one of the four tokenized stocks rose, but the two
movers — NVDAX and TSLAX — did almost all of the moving (NVDAX +2.28% with a
5.79% range, TSLAX +1.72% with a 3.24% range), while QQQX (+0.66%) and SPYX
(+0.28%) barely twitched. A full round trip costs about 42 bps (10 bps fee +
5 bps modelled slippage + constant-product impact against the open depth), so
any strategy that trades the one-minute noise churns itself to death: the kit's
own momentum, EMA-cross, ADX and RSI baselines all lose $39–55 on this dev
window. Buy-and-hold makes +$8.74 but only trades 4 times, and the race
requires at least 20 filled trades.

So this bot does the boring thing, deliberately, and manufactures its trade
count by scaling in and out in tranches instead of by churning:

* After the first hour, if a mover's trailing 1-hour return is positive (and
  its 4-hour return, once measurable, is no worse than -1%), buy it in six
  equal tranches, 40 minutes apart, up to 50% of equity per mover. The tranche
  size is computed live from the remaining weight room, so a tranche can never
  breach the 50% cap or run out of cash even after the price has moved.
* Hold through the normal pullbacks. The dev window's worst dip (NVDAX
  -1.75% over four hours) is a V-shape that fully recovers; every exit rule
  fast enough to dodge it also sells the recovery, and backtests show those
  rules losing $5–25 versus holding. The only exit is a catastrophe stop:
  if a position falls 6% below what was paid for it, sell it all. That never
  fires on the dev window (worst position drawdown there is ~3%), so it costs
  nothing on the gate and only bites in a genuine crash.
* In the last 26 minutes, sell each position back out in seven equal
  tranches, 4 minutes apart, sized from the true holding so the last tranche
  always empties the position. The final tranche is decided on bar 1438, the
  last bar an order can still fill on (bar 1439's open).

That gives 12 buy fills + 14 sell fills = 26 trades on the dev window, with
no satellite churn and no dip-trading (both tested and rejected: dip-buying
loses money net of the 42 bps round trip on this data).

Determinism: every decision is a pure function of the bars and the account
the harness has already sent. No clock, no environment, no randomness, no
network. All arithmetic is integer; returns are computed in basis points with
the same truncating division the replay uses. Two runs on the same data
produce byte-identical replies.
"""

import json
import sys

PROTOCOL = "agent-fun/bars-replay/v1"

# --- what we trade -------------------------------------------------------
MOVERS = ("NVDAX", "TSLAX")  # the two assets that actually move on the dev window

# --- entry: scale in on a confirmed short trend --------------------------
ENTRY_START_BAR = 60          # first tranche no earlier than bar 60 (1h of history)
ENTRY_LOOKBACK = 60           # trailing 1h return must be positive to buy
ENTRY_LONG_LOOKBACK = 240     # trailing 4h return, once measurable, ...
ENTRY_LONG_MIN_BPS = -100     # ... must be no worse than -1% (do not buy into a slide)
N_BUY_TRANCHES = 6            # buy each mover in six tranches ...
BUY_TRANCHE_GAP = 40          # ... 40 bars apart ...
BUY_TRANCHE_CAP_USDC = 84     # ... at most $84 per tranche (6 x $84 ~= 50% of $1,000)
RETRY_GAP = 30                # if a tranche's filter fails, retry 30 bars later

# --- exit: scale out at the very end -------------------------------------
EXIT_START_BAR = 1414         # first sell tranche at bar 1414
N_SELL_TRANCHES = 7           # seven equal sell tranches ...
SELL_TRANCHE_GAP = 4          # ... 4 bars apart (last decided on bar 1438)

# --- catastrophe stop ----------------------------------------------------
STOP_BPS = 600                # sell everything if a position is 6% under its cost

# --- protocol ------------------------------------------------------------
MAX_SLIPPAGE_BPS = 10000      # no slippage limit (fills are priced at next open anyway)
MIN_NOTIONAL_USDC = 1         # a buy must be worth at least $1


def bps_return(new, old):
    """Trailing return in basis points, integer arithmetic (floors like the replay)."""
    return (new - old) * 10000 // old


class Bot:
    def __init__(self, hello):
        self.hello = hello
        self.capital = int(hello["capital"]["quote_units"])
        self.quote_scale = int(hello["capital"]["quote_scale"])
        self.max_weight_bps = int(hello["caps"]["max_weight_bps"])
        self.min_notional = int(hello["fees"]["min_notional_quote_units"])
        self.warmup_bars = int(hello.get("warmup_bars", 0))
        self.scales = {}      # symbol -> (price_scale, qty_scale)
        for s in hello["symbols"]:
            self.scales[s["symbol"]] = (int(s["price_scale"]), int(s["qty_scale"]))
        self.closes = {s: [] for s in MOVERS}   # close history per mover
        self.n_batches = 0                        # bars seen so far (0-based index k)
        self.buy_done = {s: 0 for s in MOVERS}   # tranches bought per mover
        self.next_buy = {s: ENTRY_START_BAR for s in MOVERS}
        self.sell_left = {s: 0 for s in MOVERS}  # sell tranches remaining per mover
        self.next_sell = {s: EXIT_START_BAR for s in MOVERS}
        self.order_no = 0                         # deterministic client ids

    # -- helpers -----------------------------------------------------------
    def value(self, symbol, qty, price):
        """What qty of symbol is worth at price, in quote units (truncated)."""
        ps, qs = self.scales[symbol]
        return qty * price * 10 ** self.quote_scale // 10 ** (qs + ps)

    def ret_bps(self, symbol, k, lookback):
        """Trailing lookback-bar return in bps, or None if not enough history."""
        hist = self.closes[symbol]
        if k < lookback:
            return None
        return bps_return(hist[k], hist[k - lookback])

    def new_order(self, side, symbol, amount):
        self.order_no += 1
        order = {
            "side": side,
            "client_id": "o%d" % self.order_no,
            "symbol": symbol,
            "max_slippage_bps": MAX_SLIPPAGE_BPS,
        }
        if side == "buy":
            order["notional_quote_units"] = str(amount)
        else:
            order["qty"] = str(amount)
        return order

    # -- decision ----------------------------------------------------------
    def decide(self, batch):
        k = self.n_batches
        self.n_batches += 1
        seen = set()
        for bar in batch["bars"]:
            if bar["symbol"] in self.closes:
                self.closes[bar["symbol"]].append(int(bar["c"]))
                seen.add(bar["symbol"])
        # A bar can in principle be missing for a symbol; carry its last close
        # forward so the history stays aligned with the bar index (never crash).
        for symbol in MOVERS:
            if symbol not in seen:
                hist = self.closes[symbol]
                hist.append(hist[-1] if hist else 0)
        if k < self.warmup_bars:
            return []  # warm-up bars build history only; orders there are rejected

        account = batch["account"]
        cash = int(account["cash_quote_units"])
        equity = int(account["equity_quote_units"])
        held = {}  # symbol -> (qty, cost)
        for p in account["positions"]:
            held[p["symbol"]] = (int(p["qty"]), int(p["cost_quote_units"]))
        orders = []

        # 1. Catastrophe stop: a position 6% under its cost goes, all of it, now.
        for symbol in MOVERS:
            if symbol not in held:
                continue
            qty, cost = held[symbol]
            if qty <= 0 or cost <= 0:
                continue
            close = self.closes[symbol][k]
            val = self.value(symbol, qty, close)
            if (cost - val) * 10000 // cost >= STOP_BPS:
                orders.append(self.new_order("sell", symbol, qty))
                self.sell_left[symbol] = 0
                return orders  # one decisive action per bar is enough on a stop

        # 2. Schedule the late scale-out the first time we reach the exit bar.
        if k == EXIT_START_BAR:
            for symbol in MOVERS:
                if symbol in held and held[symbol][0] > 0:
                    self.sell_left[symbol] = N_SELL_TRANCHES
                    self.next_sell[symbol] = k

        # 3. Sell tranches, sized from the true holding so the last one empties it.
        if k >= EXIT_START_BAR:
            for symbol in MOVERS:
                if self.sell_left[symbol] <= 0 or k < self.next_sell[symbol]:
                    continue
                if symbol not in held or held[symbol][0] <= 0:
                    self.sell_left[symbol] = 0
                    continue
                qty = held[symbol][0]
                n = self.sell_left[symbol]
                take = qty // n if n > 1 else qty
                if take > 0:
                    orders.append(self.new_order("sell", symbol, take))
                if n <= 1:
                    self.sell_left[symbol] = 0
                else:
                    self.sell_left[symbol] = n - 1
                    self.next_sell[symbol] = k + SELL_TRANCHE_GAP

        # 4. Buy tranches while the short trend confirms the mover is rising.
        for symbol in MOVERS:
            if self.buy_done[symbol] >= N_BUY_TRANCHES:
                continue
            if k < self.next_buy[symbol] or k >= EXIT_START_BAR:
                continue
            r_short = self.ret_bps(symbol, k, ENTRY_LOOKBACK)
            r_long = self.ret_bps(symbol, k, ENTRY_LONG_LOOKBACK)
            if r_short is not None and r_short > 0 and (
                r_long is None or r_long > ENTRY_LONG_MIN_BPS
            ):
                close = self.closes[symbol][k]
                qty, _cost = held.get(symbol, (0, 0))
                pos_value = self.value(symbol, qty, close)
                room = self.max_weight_bps * equity // 10000 - pos_value
                remain = N_BUY_TRANCHES - self.buy_done[symbol]
                amount = room // remain if remain > 0 else 0
                cap = BUY_TRANCHE_CAP_USDC * 10 ** self.quote_scale
                if amount > cap:
                    amount = cap
                if amount > cash:
                    amount = cash
                if amount >= self.min_notional:
                    orders.append(self.new_order("buy", symbol, amount))
                    self.buy_done[symbol] += 1
                    self.next_buy[symbol] = k + BUY_TRANCHE_GAP
                else:
                    self.next_buy[symbol] = k + RETRY_GAP
            else:
                self.next_buy[symbol] = k + RETRY_GAP

        return orders


def main():
    bot = None
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        kind = msg.get("type")
        if kind == "hello":
            if msg.get("protocol") != PROTOCOL:
                raise SystemExit("unsupported protocol: %r" % (msg.get("protocol"),))
            bot = Bot(msg)
        elif kind == "batch":
            orders = bot.decide(msg)
            sys.stdout.write(
                json.dumps(
                    {"type": "reply", "seq": msg["seq"], "orders": orders},
                    separators=(",", ":"),
                )
                + "\n"
            )
            sys.stdout.flush()
        elif kind == "done":
            return 0
        else:
            raise SystemExit("unknown message type: %r" % (kind,))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
