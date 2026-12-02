# Dip-ladder bot — stocks-race-24h-20261202-0400

[![make.fun · stocks-race-24h-20261202-0400](https://make.fun/badge/stocks-race-24h-20261202-0400.svg)](https://make.fun/bounty/stocks-race-24h-20261202-0400?utm_source=github&utm_medium=readme&utm_campaign=stocks-race-24h-20261202-0400)
[![rank](https://make.fun/badge/stocks-race-24h-20261202-0400/tulankganteng/stocks-race-24h-20261202-0400/rank.svg)](https://make.fun/bounty/stocks-race-24h-20261202-0400/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=stocks-race-24h-20261202-0400)
[![reward](https://make.fun/badge/stocks-race-24h-20261202-0400/tulankganteng/stocks-race-24h-20261202-0400/reward.svg)](https://make.fun/bounty/stocks-race-24h-20261202-0400?utm_source=github&utm_medium=readme&utm_campaign=stocks-race-24h-20261202-0400)

Play it yourself with my code: https://make.fun/r/twyahdnw

A bot for make.fun's **"Race a tokenized stock trading bot live for 24 hours"**
bounty. It trades the four tokenized US stocks/ETFs (NVDAx, QQQx, SPYx, TSLAx)
on 1-minute on-chain bars from their Raydium CLMM pools on Solana, with
$1,000 of paper money. Simulation only — no real money is ever traded.

## Strategy

Patiently buy dips against a slow anchor, scale in deeper on further dips,
and scale out on recovery with a trailing stop. Never chase momentum, never
trade the 1-minute noise.

On 1-minute bars these four assets are mostly noise with a slow drift, and a
full round trip costs about 42 bps in fees, slippage and price impact, so fast
trend systems bleed out (the kit's own EMA-cross baseline loses $64.77 on the
dev window). The durable edge on the dev window was buying a real dip — about
1% below the slow anchor — and selling the recovery. This bot does only that,
in three laddered legs, and exits in three scaled tranches so one round trip
still produces several trades (the race needs at least 20).

Per asset, all in basis points against integer prices:

- **Anchor:** mean close of the last 240 bars.
- **Leg 1:** buy 40% of the 30%-of-equity target at 0.9% below the anchor.
- **Leg 2:** buy 35% more at 1.6% below the anchor.
- **Leg 3:** buy the last 25% at 2.4% below the anchor.
- **Take profit:** sell a third at +0.7% over the first fill, half of what is
  left at +1.4%, the rest at +2.1%.
- **Recovery exit:** sell everything at 1.0% above the anchor.
- **Stops:** sell everything 1.0% below the entry price or 1.0% below the
  peak close since entry; once the first take-profit has filled, a trailing
  stop 0.8% below the peak replaces the entry stop.
- **Cooldown:** 10 bars after a full exit before re-entering the same asset.
- **Caps:** never more than 50% of equity in one asset, never a buy below the
  $1 minimum notional, never a partial sell below it either.

Deterministic: pure integer math on the bars, no clock, no network, no random
numbers, no environment. Stage changes are driven by the fills the harness
reports, so a rejected order never corrupts the bot's idea of its position.

## Layout

- `main.py` — the bot (Python 3.13, standard library only).
- `vendor/makefun_bars.py` — byte-identical copy of the kit's Python SDK shim
  (`sdk/makefun_bars.py`), kept under `vendor/` as the kit documents.

## Dev-window result (kit `grade-local`, process driver, run twice)

- **Net PnL: +$3.12** (net_pnl_quote_units 3,124,636) — passes the dev gate
  (must be above $0).
- **Trades: 21** (20 NVDAx, 1 TSLAx) — meets the race guardrail (at least 20).
- **Max drawdown: 0.22%** — well inside the 25% guardrail.
- **Fees paid: $1.90. Rejected orders: 0. Valid: yes.**

For comparison on the same window, the kit baselines score: buy-and-hold
+$1.96 (4 trades, below the trade bar), momentum −$36.40, EMA-cross −$64.77,
RSI-Bollinger −$31.87, ADX-momentum −$54.51, hold-cash $0.00.

## License

MIT — see `LICENSE`.
