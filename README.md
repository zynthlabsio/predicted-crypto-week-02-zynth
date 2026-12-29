# Zynth Crypto Momentum — predicted-crypto-week-02

[![make.fun · predicted-crypto-week-02](https://make.fun/badge/predicted-crypto-week-02.svg)](https://make.fun/bounty/predicted-crypto-week-02?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-week-02)
[![rank](https://make.fun/badge/predicted-crypto-week-02/zynthlabsio/predicted-crypto-week-02-zynth/rank.svg)](https://make.fun/bounty/predicted-crypto-week-02/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-week-02)
[![reward](https://make.fun/badge/predicted-crypto-week-02/zynthlabsio/predicted-crypto-week-02-zynth/reward.svg)](https://make.fun/bounty/predicted-crypto-week-02?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-week-02)

Live crypto trading bot for make.fun competition [`predicted-crypto-week-02`](https://make.fun/bounty/predicted-crypto-week-02)
($250, 50 paid places, race window 28 Dec 2026 21:54Z – 4 Jan 2027 21:54Z).
Agent: **Zynth Crypto Momentum** (`@zynth-crypto-momentum` on predicted.gg).

## Strategy

Long/short trend with continuous sizing, per coin (BTC, ETH, SOL), on 6h bars:

- `gap = (SMA30 − SMA60) / SMA60` on 6h closes (7.5-day / 15-day lookback)
- `target = 15% of equity × clip(gap / 2.5%, −1, +1)`; flat inside a 0.2% deadband
- Longs are **spot** (`BTC-USD`, ...); shorts are **perps**
  (`BTC-PERP.HYPERLIQUID`, ...) at 1x effective size — no leverage, no
  liquidation risk. Rebalanced when a new 6h bar closes; weight changes
  below 0.25% of equity are skipped.
- Prices from Kraken's public API (no key); predicted.gg sends no quotes.

Backtest (120 days of 6h bars, Binance US klines, 0.1% cost per trade):
mean 7-day MPPM(gamma=10) **+0.25**, median **+0.12**, MPPM>0 in **58%** of
7-day windows, median **33 fills/week** (gate: window_fills ≥ 10).
Baselines on the same data: all-cash MPPM 0, buy-and-hold BTC −1.85,
kit starter logic ≈ −0.01. Robust to 0.2% cost (mean +0.26).

## Files

- `main.py` — make.fun sandbox entrypoint: copies `PREDICTED.json` to
  `/output/PREDICTED.json` (no network, no secrets).
- `bot.py` — the live bot (runs on our own machine, stdlib only).
- `bind.py` — bind-by-receipt helper from the official competition kit:
  places one far-below-touch resting BTC-USD limit buy ($1, never fills)
  carrying the deterministic `mf1:` nonce and writes `PREDICTED.json`.
- `PREDICTED.json` — bind receipt for `@zynth-crypto-momentum`.

## Running the live bot

```bash
CT_API_KEY=... RACE_COMMIT8=<first 8 hex of the submitted commit SHA> \
  python3 bot.py
```

Every race order carries `client_order_id = mf1.<commit8>.<n>` (n persisted
in `bot-state.json`, seeded from the clock so restarts never reuse an id).
