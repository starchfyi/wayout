"""Build the exit-cost report for one token.

One function, ``analyze``, takes an address and an amount and returns everything
the UI needs: the token identity, the depth it sits on, which estimator was
used, the round trip, the scenario table, and the plain-language flags.

The report never invents a number. If the tape is unusable it says so and falls
back to pool depth; if there is no liquidity at all it refuses to quote instead
of showing a made-up zero.
"""

from __future__ import annotations

import time
from datetime import datetime, timezone

from . import depth
from .cg import CoinGecko, _num

SOLANA_PREFIX = "solana_"
# Try the tightest window first: a one hour window has almost no drift, so the
# spread of fill prices is depth and fees rather than the token moving.
TRADE_WINDOWS_HOURS = (1.0, 6.0, 24.0)


def _token_id(address):
    return SOLANA_PREFIX + address


def _within_hours(timestamp, hours):
    age = _hours_since(timestamp)
    return age is not None and age <= hours


def _pool_spot(pool, address):
    """This token's price inside one specific pool (base or quote side)."""
    if (pool.get("base_token") or "").endswith(address):
        return pool.get("base_price_usd")
    if (pool.get("quote_token") or "").endswith(address):
        return pool.get("quote_price_usd")
    return None


def _hours_since(timestamp):
    if not timestamp:
        return None
    try:
        clean = timestamp.replace("Z", "+00:00")
        then = datetime.fromisoformat(clean)
        if then.tzinfo is None:
            then = then.replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - then).total_seconds() / 3600.0
    except ValueError:
        return None


def analyze(address, amount_usd=500.0, client=None, pages=2):
    client = client or CoinGecko()
    address = (address or "").strip()

    info = client.token_info(address) or {}
    pools = client.token_pools(address, pages=pages)
    pools = [p for p in pools if p.get("reserve_usd")]
    pools.sort(key=lambda p: p["reserve_usd"], reverse=True)

    if not pools:
        return {
            "ok": False,
            "reason": "no_liquidity",
            "address": address,
            "message": "no onchain pools found for this token on solana. nothing to quote.",
            "token": {"address": address, "name": info.get("name"), "symbol": info.get("symbol")},
        }

    reserve_usd = sum(p["reserve_usd"] for p in pools)
    volume_24h = sum(p.get("volume_24h") or 0.0 for p in pools)
    target = _token_id(address)

    # Spot price: the price of this token on its deepest pool, on whichever side
    # it happens to sit.
    deepest = pools[0]
    spot = _pool_spot(deepest, address)

    # Tape: pull trades from the two deepest pools, then keep the tightest window
    # that still has enough fills. Each pool is measured against its own median
    # fill price, so price drift over the window is not counted as slippage.
    trade_batches = []
    for pool in pools[:2]:
        trades = client.pool_trades(pool["address"], min_usd=5)
        for window in TRADE_WINDOWS_HOURS:
            subset = [t for t in trades if _within_hours(t.get("block_timestamp"), window)]
            if len(subset) >= 20:
                trades = subset
                break
        if trades:
            trade_batches.append((address, trades))
    samples = depth.usable_trades(trade_batches)
    estimator = depth.choose_estimator(samples, reserve_usd)
    if estimator is None:
        return {
            "ok": False,
            "reason": "no_depth",
            "address": address,
            "message": "pools exist but carry no usable reserve. cannot quote an exit.",
            "token": {"address": address, "name": info.get("name"), "symbol": info.get("symbol")},
        }

    quote = depth.round_trip(amount_usd, estimator)
    band = depth.band_for(quote["total_cost"])
    amounts = _scenario_amounts(reserve_usd, amount_usd)
    scenarios = depth.scenarios(estimator, amounts)

    return {
        "ok": True,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "token": {
            "address": address,
            "name": info.get("name"),
            "symbol": info.get("symbol"),
            "image": info.get("image_url"),
            "decimals": info.get("decimals"),
            "price_usd": spot,
            "holders": (info.get("holders") or {}).get("count"),
        },
        "depth": {
            "reserve_usd": round(reserve_usd, 2),
            "pools": len(pools),
            "deepest_pool": deepest.get("name"),
            "deepest_pool_age_hours": _hours_since(deepest.get("created_at")),
            "volume_24h_usd": round(volume_24h, 2),
        },
        "estimator": {
            "method": estimator["method"],
            "fee": round(estimator["intercept"], 6),
            "slope_per_usd": estimator["slope"],
            "samples": estimator["samples"],
            "r2": None if estimator["r2"] is None else round(estimator["r2"], 3),
        },
        "quote": quote,
        "scenarios": scenarios,
        "scenario_amounts": amounts,
        "band": band,
        "flags": build_flags(info, pools, reserve_usd, volume_24h, estimator),
        "sources": {
            "api": client.auth_mode,
            "endpoints": [
                "onchain/networks/solana/tokens/{address}/info",
                "onchain/networks/solana/tokens/{address}/pools",
                "onchain/networks/solana/pools/{pool}/trades",
            ],
            "quote_age_seconds": 0,
            "built_at": int(time.time()),
        },
    }


def _scenario_amounts(reserve_usd, base_amount):
    """Six distinct sizes from the retail end to a tenth of the pool."""
    raw = {100.0, 500.0, 2000.0, 10000.0, float(base_amount)}
    if reserve_usd > 0:
        for fraction in (0.001, 0.01):
            raw.add(round(reserve_usd * fraction, -1))
    # Round before deduping: 2000 and 1999.7 are the same row to a reader.
    counts = {}
    for amount in raw:
        if amount <= 0:
            continue
        key = round(amount) if amount >= 100 else round(amount, 1)
        counts[key] = counts.get(key, 0) + 1
    ordered = sorted(counts)
    if len(ordered) > 6:
        # Keep the smallest, the largest, and the sizes nearest the order.
        keep = {ordered[0], ordered[-1]}
        for amount in sorted(ordered, key=lambda a: abs(a - base_amount)):
            if len(keep) >= 6:
                break
            keep.add(amount)
        ordered = sorted(keep)
    return ordered


def build_flags(info, pools, reserve_usd, volume_24h, estimator):
    """Plain-language facts that change the decision, in order of severity.

    These are facts with thresholds, not a score: each line says what was
    observed and why it matters. Anything unmeasured is simply absent.
    """
    flags = []
    holders = (info.get("holders") or {})
    distribution = holders.get("distribution_percentage") or {}

    if info.get("is_honeypot") == "yes":
        flags.append({"level": "block", "text": "flagged as a honeypot by coingecko: buys work, sells may not."})
    if str(info.get("mint_authority") or "no").lower() == "yes":
        flags.append({"level": "warn", "text": "mint authority is still live. the supply is whatever the key says it is."})
    if str(info.get("freeze_authority") or "no").lower() == "yes":
        flags.append({"level": "warn", "text": "freeze authority is live. your wallet can be frozen."})

    top10 = _num(distribution.get("top_10"))
    if top10 is not None and top10 >= 50:
        flags.append({"level": "warn", "text": "%.0f%% of supply sits in the top 10 wallets." % top10})
    elif top10 is not None and top10 >= 25:
        flags.append({"level": "note", "text": "%.0f%% of supply sits in the top 10 wallets." % top10})

    if reserve_usd < 50_000:
        flags.append({"level": "warn", "text": "total pool reserve is %s. a normal order moves it." % _money(reserve_usd)})
    if volume_24h and reserve_usd and reserve_usd < 5_000_000 and volume_24h / reserve_usd < 0.05:
        flags.append({"level": "note", "text": "only %s traded in 24h against %s of pool. the price you see is not one you can trade at." % (_money(volume_24h), _money(reserve_usd))})
    if estimator["method"] == "estimated":
        flags.append({"level": "note", "text": "too few fills to measure slippage, so the exit is modelled from pool depth."})
    elif estimator["method"] == "blended":
        if estimator.get("floor_source") == "measured":
            flags.append({"level": "note", "text": "fee measured from %d real fills, depth of the order modelled from pool reserves." % estimator["samples"]})
        else:
            flags.append({"level": "note", "text": "%d real fills sat inside the pool fee, so the fee tier is used and depth of the order is modelled from reserves." % estimator["samples"]})
    elif estimator["method"] == "measured":
        flags.append({"level": "note", "text": "%d real fills measured at this size range, r2 %.2f." % (estimator["samples"], estimator.get("r2") or 0.0)})
    if not flags:
        flags.append({"level": "ok", "text": "no authority, concentration or depth warnings from the data available."})
    return flags


def _money(value):
    if value is None:
        return "unknown"
    if value >= 1_000_000:
        return "$%.1fm" % (value / 1_000_000.0)
    if value >= 1_000:
        return "$%.0fk" % (value / 1_000.0)
    return "$%.0f" % value
