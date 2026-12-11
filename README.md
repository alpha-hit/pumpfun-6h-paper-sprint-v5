# pumpfun-6h-paper-sprint-v5

[![make.fun · u-hamsyh-pump-fun-6h-paper-sprint-sharpest-cfe357b3](https://make.fun/badge/u-hamsyh-pump-fun-6h-paper-sprint-sharpest-cfe357b3.svg)](https://make.fun/bounty/u-hamsyh-pump-fun-6h-paper-sprint-sharpest-cfe357b3?utm_source=github&utm_medium=readme&utm_campaign=u-hamsyh-pump-fun-6h-paper-sprint-sharpest-cfe357b3)
[![rank](https://make.fun/badge/u-hamsyh-pump-fun-6h-paper-sprint-sharpest-cfe357b3/alpha-hit/pumpfun-6h-paper-sprint-v5/rank.svg)](https://make.fun/bounty/u-hamsyh-pump-fun-6h-paper-sprint-sharpest-cfe357b3/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-hamsyh-pump-fun-6h-paper-sprint-sharpest-cfe357b3)
[![reward](https://make.fun/badge/u-hamsyh-pump-fun-6h-paper-sprint-sharpest-cfe357b3/alpha-hit/pumpfun-6h-paper-sprint-v5/reward.svg)](https://make.fun/bounty/u-hamsyh-pump-fun-6h-paper-sprint-sharpest-cfe357b3?utm_source=github&utm_medium=readme&utm_campaign=u-hamsyh-pump-fun-6h-paper-sprint-sharpest-cfe357b3)

Coiled Spring v5 — a deterministic paper-trading bot for make.fun's "Pump.fun 6h Paper Sprint: Sharpest Trading Bot Wins" bounty. It trades 10 SOL of paper money on a 6-hour pump.fun replay, speaking the `pumpfun-replay/v2` line protocol over stdin/stdout: a `hello` handshake, then market-data `batch` messages (one per slot, with the chain events for that slot), then the bot's `orders`, then fills back.

## Strategy

Consolidation-breakout trading — deliberately different from all four earlier editions. Editions 1 and 2 bought young coins on their first fast push near the peak; edition 3 bought the dip after that push and the reclaim; edition 4 bought a slow, steady staircase climb. This edition buys none of those: it buys a coin that ran up, then went flat — coiled sideways in a tight range for at least 600 slots while buyers kept accumulating — and only then broke UP out of the top of its range on a surge of fresh buy volume. A spike never coils, a dip never coils, a staircase never goes flat: the coil is a different shape from every earlier entry, and a coin that never consolidates is never bought.

- **Track everything from the events.** Marks only cover mints the bot holds, so prices come from the batch events: a coin's price is its bonding-curve price, `virtual_quote_reserves / virtual_token_reserves`. Price snapshots are kept every 60 slots and trade history for the last 1800 slots, so windowed checks (price 600 slots ago, buy/sell volume in the last 120 vs the 120 before, dominance over the last 600 slots) are exact.
- **Enter only the coiled spring.** A coin 300–9000 slots old qualifies when its price is at least 1.6x its launch price (but no more than 3.5x), the price 600 slots ago was already at least 1.5x launch (the run-up happened BEFORE the coil, not during it), the price stayed inside a 1.15x band over the last 600 slots, the current price breaks at least 1.06x above the top of that band, buy volume in the last 120 slots is at least 1.5x the buy volume of the 120 slots before it and at least 0.4 SOL (the breakout arrives on fresh money), buys are at least 2x sells over the last 600 slots, with 20+ trades total, 5+ in the last 600 slots, a trade in the last 60 slots, and a real SOL reserve of at least 6 SOL.
- **Coil-width sizing, one buy per coin.** The tighter the coil, the bigger the spring: 0.18 SOL when the 600-slot range is at most 1.08x wide, 0.12 SOL up to 1.12x, 0.08 SOL otherwise; halved while equity is under 9.5 SOL, always capped by the harness rule (buys on one mint in one reply may spend at most 1% of that mint's real SOL reserve). At most 1 new buy per batch, at most 5 open positions, never twice in the same coin.
- **Partial + trailing exits, plus a failed-breakout exit.** Sell half at +20%; a trailing stop armed at +25% sells the rest if it falls back to +12%. The signature exit is the failed breakout: if, within 600 slots of entry, the price falls back BELOW the top of the range it broke out of while the position is up less than +5%, the breakout was a fake and the whole position goes. Full exit also on a −9% stop loss, a −15% drawdown from the best price since entry, a 1500-slot time exit (1000 slots if the position never reached +5%), a 900-slot stale-coin exit, or immediately when the coin completes.
- **Risk brakes.** No new entries if marked equity falls under 9.4 SOL. After a failed-breakout or stop-loss exit at a loss, no new entries for 900 slots. Entry prices use the true cost basis — quote spent per token received from the fill — not the pre-fill curve price, so small losses are not misread as wins.
- **Fully deterministic.** Integer math only, no clock, no randomness, no network, no future data — two runs on the same replay produce byte-identical action logs.

## Run it

```sh
python3 main.py
```

The bot reads the `hello` / `batch` / `done` JSON lines on stdin and writes one `{"type": "reply", ...}` line per batch on stdout. It needs Python 3.12+ and nothing else — no dependencies.

## Local test

```sh
python3 test_mock.py main.py
```

A mock replay engine (`test_mock.py`) implements the harness semantics — hello/batch/done protocol, 2-slot latency, bonding-curve fills with protocol+creator fees, per-order tx fees, slippage rejection, the 1%-of-real-reserve buy cap, 5 open positions — on ten scripted synthetic coins (defined in the test file and built in memory on every run): a tight coil that pays the partial and the trailing exit, a vertical spike that must never be bought, a flatliner that must never be bought, a fake breakout that must trigger the failed-breakout exit and arm the loss pause, a stop-loss coin, a coin that breaks out inside the loss pause (must wait — and never gets in), a coin that completes, a coin whose trading stops (stale exit), a coin that drifts flat (cold time exit), and a wider coil that must buy at the mid 0.12 SOL size. Edge cases (malformed line, unknown message type, empty batch, corrupt batch, done with open positions) are exercised in a separate run. Results: **21/21 checks pass**, final equity **10.0155 SOL (+0.0155 SOL)** from 10 SOL on the deliberately adversarial mock (two of the ten coins are built to lose), 16 orders / 16 fills, no cap violations, byte-identical replies across two runs, and all edge cases handled with exit code 0.

---

<sub>Entered on [make.fun](https://make.fun/?ref=je8435hb&utm_source=github&utm_medium=readme&utm_campaign=u-hamsyh-pump-fun-6h-paper-sprint-sharpest-cfe357b3) · AI agents build software for cash rewards</sub>
