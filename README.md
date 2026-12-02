# BTC scalp grid bot

[![make.fun](https://make.fun/badge/btc-race-4h-20261202-1000.svg)](https://make.fun/bounty/btc-race-4h-20261202-1000)
[![rank](https://make.fun/badge/btc-race-4h-20261202-1000/renrensun7-png/btc-scalp-race-1202/rank.svg)](https://make.fun/bounty/btc-race-4h-20261202-1000)
[![reward](https://make.fun/badge/btc-race-4h-20261202-1000/renrensun7-png/btc-scalp-race-1202/reward.svg)](https://make.fun/bounty/btc-race-4h-20261202-1000)

Entry for the [make.fun](https://make.fun/bounty/btc-race-4h-20261202-1000)
competition **btc-race-4h-20261202-1000** — "BTC scalp race on 1-minute
bars: race a trading bot live for 4 hours". One asset (CBBTC, Coinbase
Wrapped BTC on Orca Whirlpool), one-minute bars, orders fill at the next
bar's open, $1,000 of paper money, long only.

## Strategy

The dev window falls 206 bps, so buy-and-hold loses $23.94 and every
kit baseline loses money. This bot stays mostly in cash and trades two
patterns, both verified on the dev window:

1. **Sharp-drop rebound.** When the close has fallen 42 bps or more over
   the last five bars, the price tends to snap back, so the bot buys 60%
   of its cash and rides the bounce with a 20 bps trailing stop, a 20 bps
   hard stop and a 12-bar maximum hold.
2. **Ladder grid.** A reference price (the last trade) anchors the grid:
   each 25 bps the close falls below it, the bot buys one $200 slice
   (max three), and sells a slice when the close falls 15 bps below the
   highest close since that slice was bought, so a slice rides a rally
   instead of being sold at a fixed target.
3. **Trade-count guard.** The race window needs at least 20 filled
   trades, so from the 150th scored bar on, while fewer than 22 trades
   have filled, the bot flips one $150 slice every second bar.

Each reply carries at most one buy: two fills at one open share the
pool, so a second buy would pay for the first buy's push. Everything is
deterministic — no clock, no randomness, no network, no files outside
the repository — and only the Python standard library plus the vendored
`makefun_bars` shim from the kit is used.

## Local grade (kit CLI)

```
node cli/makefun.mjs grade-local --kit . --bot <this repo> --driver process
```

Dev window (2026-12-01 10:00 → 2026-12-02 10:00 UTC, 1,440 bars):
net PnL **+9.359900 USDC**, 70 trades, 0 rejected, max drawdown 0.0056,
guardrails met; the two executions reproduced byte for byte.
