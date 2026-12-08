# wayout

**if you buy $2,000 of this token, how much do you get back when you sell it?**

Most tools answer a different, easier question: how much slippage does the buy
cost. That number is useless on a small pool, because the sell is the expensive
half. `wayout` prices the whole round trip and puts it in one line.

live at **[starch.fyi/wayout](https://starch.fyi/wayout/)** · 60s walkthrough
**[demo.mp4](https://starch.fyi/wayout/demo.mp4)**

![bonk, a deep pool](docs/deep.png)

![a fresh pool where the answer is 20%](docs/thin.png)

## what it actually computes

Two legs, each priced from the same curve:

```
cost(size) = fee + slope * size
out        = size * (1 - buy) * (1 - sell)
```

`fee` and `slope` are chosen from whatever the data supports, in this order:

| method | when | fee | slope |
|---|---|---|---|
| `measured` | the tape has shape: 12+ fills, 3+ size buckets, positive slope, r² ≥ 0.2 | fitted intercept | fitted slope |
| `blended` | fills exist but the size/impact relation is noise | observed fee floor, or the pool fee tier if the floor is below it | constant-product, `1 / (reserve / 2)` |
| `estimated` | no usable tape | pool fee tier | constant-product |

Fills are grouped into log-spaced size buckets and each bucket contributes its
median, so one lucky print cannot bend the line (a $12 fill and a $4,000 fill
differ by two orders of magnitude, and unweighted least squares on that is how
you get a negative slope and a nonsense answer).

The reference price for each fill is the **median price inside its own pool
window**, not the pool spot price at request time. Comparing a six-hour-old fill
to a live price measures price drift and calls it slippage; that is exactly how
a deep pool ends up "costing 30%" in tools that skip this step.

Both legs are composed, not added, so the answer can never claim more than 100%
of your money is gone. `round_trip` is a pure function and is unit tested against
the 50%-each-way case, which must leave a quarter.

## flags, not a score

The verdict band (`cheap` … `exit problem`) is a threshold on the round-trip
cost. Everything else is a fact with a threshold:

- honeypot flag from CoinGecko, mint authority live, freeze authority live
- top-10 wallet concentration at 25% / 50%
- total pool reserve under $50k
- 24h volume under 5% of depth, on a pool under $5M
- which estimator was used, and how many fills it had

No composite score, because the weights would be invented. Each line says what
was observed and why it matters.

## run it

stdlib only, no install step, python 3.9+:

```sh
python3 -m unittest discover -s tests     # 34 tests, no network
python3 -m wayout.cli BONK --amount 2000  # one report, text
python3 -m wayout.cli BONK --json         # the same report as json
python3 -m wayout.serve                   # web ui on http://127.0.0.1:9722
```

The CLI and server need a CoinGecko key for the onchain endpoints: set
`COINGECKO_API_KEY`, or put it in `~/.starch-accounts/coingecko`. The key is read
once per request into a request header, never logged, never written to cache.

Without a key the server serves the captured reports in `data/snapshot.json`
(seven tokens, built with `python3 -m wayout.snapshot`) and labels them with
their age, so the UI is still runnable and honest about being stale.

## api

```
GET /api/exit?token=bonk&amount=2000
GET /api/exit?token=<solana address>&amount=250
GET /api/search?q=bonk
GET /api/health
```

`token` accepts a symbol or a base58 mint address. Resolving by symbol goes
through the ranked coin index first (so the real token wins over its impostors)
and falls back to pool search. Every report carries `sources.endpoints` and
`sources.api` (`pro` / `public` / `snapshot`) so a number can always be traced
back to the calls that produced it.

## layout

```
wayout/depth.py     the estimator and round-trip math, pure functions
wayout/report.py    one token in, one report out; flags and scenarios
wayout/cg.py        cached CoinGecko client, key stays in one header
wayout/serve.py     stdlib http server, /api/*, static files, snapshot fallback
wayout/cli.py       the README path: one command, one report
wayout/snapshot.py  capture and replay a fixed set of reports
web/                the single-page ui, no framework, no build step
tests/              34 stdlib tests: math, report, http surface, snapshot
```

## what this does not model

- **your** priority fee, tip, or landing failure rate
- aggregator routing across pools (a Jupiter route can beat a single-pool quote)
- MEV and sandwich risk on the way in
- price drift past the trade window; the median reference cancels drift inside
  the window, not outside it
- tokens whose liquidity lives in an AMM the index does not cover

So the number is a floor on what the order book charges, not a promise. It is
the number you check before you decide the trade is cheap, and it is deliberately
willing to say "there is no exit at this size".

## built with

CoinGecko onchain API (`/onchain/networks/solana/tokens/{address}/{info,pools}`,
`/onchain/networks/solana/pools/{pool}/trades`, `/onchain/search/pools`).

Built for the Long Tail hackathon, Consumer Apps track, december 2026.
