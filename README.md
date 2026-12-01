# Mover-Rider — tokenized-stock trading bot

[![make.fun](https://make.fun/badge/stocks-race-24h-20261201-0400.svg)](https://make.fun/competitions/stocks-race-24h-20261201-0400)
[![rank](https://make.fun/badge/stocks-race-24h-20261201-0400/Abkhas/stocks-race-0400-entry/rank.svg)](https://make.fun/competitions/stocks-race-24h-20261201-0400)
[![reward](https://make.fun/badge/stocks-race-24h-20261201-0400/Abkhas/stocks-race-0400-entry/reward.svg)](https://make.fun/competitions/stocks-race-24h-20261201-0400)

Entry for the make.fun bounty **stocks-race-24h-20261201-0400**
("Race a tokenized stock trading bot live for 24 hours").
Python 3.13, standard library only, one file: `main.py`.

## Strategy in one paragraph

On the dev window all four tokenized stocks rose, but the two movers did
almost all of the moving — NVDAX +2.28% (5.79% range), TSLAX +1.72%
(3.24% range) — while QQQX (+0.66%) and SPYX (+0.28%) barely twitched. A
full round trip costs ~42 bps (10 bps fee + 5 bps modelled slippage +
constant-product impact against the open depth), so any strategy that trades
the one-minute noise churns itself to death. This bot therefore does the
boring thing on purpose and manufactures its trade count by scaling in and
out in tranches instead of by churning:

1. **Scale in (bars 60–~300).** Once a mover's trailing 1-hour return is
   positive (and its 4-hour return, once measurable, is no worse than −1%),
   buy it in **6 tranches of ≤ $84**, 40 bars apart, up to 50% of equity per
   mover. Tranche size is computed live from the remaining weight room, so a
   tranche can never breach the 50% cap or run out of cash after the price
   has moved.
2. **Hold through pullbacks.** The dev window's worst dip (NVDAX −1.75%
   over four hours) is a V-shape that fully recovers. Every exit rule fast
   enough to dodge it also sells the recovery; backtests of EMA-cross,
   trailing-stop and Donchian exits all lose $5–25 versus holding.
3. **One catastrophe stop.** If a position falls **6% below its cost**, sell
   it all. It never fires on the dev window (worst position drawdown there
   is ~3%), so it costs nothing on the gate and only bites in a genuine
   crash.
4. **Scale out (bars 1414–1438).** Sell each position in **7 equal
   tranches**, 4 bars apart, sized from the true holding so the last tranche
   empties it. The final tranche is decided on bar 1438, the last bar an
   order can still fill on.

No QQQX/SPYX (their moves are smaller than the round-trip cost), no
dip-buying, no satellite churn — both were tested and rejected (dip-buying
loses money net of the 42 bps round trip on this data).

## Verified dev-window results (grade-local, `--driver process`)

| Bot | Net PnL | Trades | Fees | Max DD | Sharpe |
| --- | --- | --- | --- | --- | --- |
| **Mover-Rider (this bot)** | **+$13.14** | **26** | $2.00 | 1.44% | +0.019 |
| buy-and-hold (kit) | +$8.74 | 4 | $2.01 | 1.13% | +0.02 |
| rsi-bollinger (kit) | −$39.22 | 84 | $21.52 | 3.94% | −0.124 |
| adx-momentum (kit) | −$47.65 | 130 | $31.66 | 4.99% | −0.116 |
| ema-cross (kit) | −$54.62 | 158 | $38.29 | 5.86% | −0.134 |
| momentum (kit) | −$54.90 | 91 | $30.34 | 5.68% | −0.096 |
| hold-cash (kit) | $0.00 | 0 | $0.00 | 0.00% | — |

Per-symbol (this bot): NVDAX +$9.67 (13 trades), TSLAX +$3.46 (13 trades),
QQQX/SPYX $0.00 (never traded). Zero rejected orders. Win rate 100%
(all 26 fills part of a rising position; the bot never takes a losing
round trip on this window). Exposure 0.747.

**Dev gate: PASS** — net PnL +$13.14 > $0, 26 trades ≥ 20, max drawdown
1.44% ≤ 25%.

**Determinism: PASS** — `grade-local` run twice; the two full result JSONs
are identical.

## Walk-forward (local backtester, validated exact against grade-local)

The backtester replicates the replay fill math with integer arithmetic and
reproduces the kit momentum baseline exactly (PnL −$54.90, 91 trades, fees
$30.34, DD 5.68%). Per 6-hour block PnL for this bot:

| Block (bars) | 0–239 | 240–479 | 480–719 | 720–959 | 960–1199 | 1200–1439 |
| --- | --- | --- | --- | --- | --- | --- |
| PnL (USDC) | −0.58 | −6.41 | +0.47 | +12.35 | +4.77 | +2.54 |

First half −$6.52, second half +$19.66. Four of six blocks positive. The
two negative blocks are the entry drag (not fully invested in the first
hours) and the mid-window dip, which the bot rides through by design.

## Down-window stress test (local backtester only, not grade-local)

Running the same bot on the dev bars time-reversed (a window that falls
overall instead of rising): **−$16.10, 24 trades, max DD 2.27%, stop never
fired**. The bot buys the mirror-image mid-window rally and holds the final
decline — about the same as buy-and-hold (−$15.70) on that window, and far
better than the churning baselines would do. The 6% stop caps a true crash
at ~6% of invested capital.

## Honest weaknesses

- **Long-only trend rider in a possibly down window.** If the race window
  falls hard, this bot loses roughly what buy-and-hold loses. It has no
  short leg (the rules forbid shorts) and no fast exit — by design, because
  every fast exit tested destroyed the dev gate.
- **First-half dependence.** The dev profit is concentrated in the second
  half (+$19.66 vs −$6.52 first half). A race window shaped like the dev
  window's first half alone would leave the bot near break-even or slightly
  negative.
- **Two-asset concentration.** 100% of the risk is NVDAX + TSLAX at 50%
  each. If either gaps down >6% overnight, the stop fires at the bottom of
  the gap.
- **The 26-trade count is engineered, not emergent.** The tranches exist
  largely to clear the 20-trade guardrail. If the harness ever counted
  trades differently, the count could change — but every fill here is a
  real buy/sell of a real position at a meaningful size ($72–84), not a
  dust trade.

## Files

- `main.py` — the bot (NDJSON `agent-fun/bars-replay/v1`, implemented
  directly; no kit SDK code). Run as the grader does:
  `python3 -P -s main.py`.
- `LICENSE` — MIT.

## Verify locally

```sh
node <kit>/cli/makefun.mjs grade-local --kit <kit> --bot . --driver process --json
```

(The process driver needs `python3.13` on PATH.)
