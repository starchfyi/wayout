"""Exit-cost math: how much of your money survives buying and selling back.

Everything here is pure. No network, no clock, no files. The point of the
module is that a number you show a person ("getting out costs 6%") can be
traced to a formula and a set of real observations.

Two estimators are implemented, in order of preference:

1. ``fit_from_trades`` - least squares on real fills: ``impact = intercept + slope * size``.
   This is what actually happened to other people at these sizes. It is used
   whenever a token has enough trades to fit.
2. ``model_from_reserves`` - constant-product approximation from pool depth:
   ``impact = size / (reserve_usd / 2)``. Used when the tape is too thin to fit,
   which is exactly when the model is the only thing left.

Both return *relative* cost (0.06 = 6 cents per dollar), so a round trip is
just the two costs composed.
"""

from __future__ import annotations

# A pool fee is charged on both legs of a round trip. 30bps is the common
# Solana AMM tier; the fit replaces this with the observed intercept whenever
# there are enough fills to measure it.
DEFAULT_FEE = 0.003

# Below this many usable fills a least squares fit is noise pretending to be
# data, so the reserve model is used instead.
MIN_TRADES_FOR_FIT = 12

# Fills smaller than one dollar tell us nothing about depth.
MIN_TRADE_USD = 1.0


def _num(value):
    try:
        if value is None:
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def usable_trades(batches, min_usd=MIN_TRADE_USD):
    """Normalise raw trade rows into ``{size_usd, impact}`` observations.

    ``batches`` is a list of ``(base_address, trades)``. The reference price is
    the *median price of the token inside that same batch*, not the pool's spot
    price now. That matters: comparing a six-hour-old fill to a live price
    measures price drift and calls it slippage, which is how a $10k order in a
    deep pool ends up "costing 30%". The median of the window cancels drift and
    leaves the thing we actually want, which is how far each fill printed from
    the middle of its own market.
    """
    out = []
    for base_address, trades in batches:
        parsed = []
        for tr in trades or []:
            kind = (tr.get("kind") or "").lower()
            if kind not in ("buy", "sell"):
                continue
            amount, price = _amount_and_price(tr, base_address)
            amount, price = _num(amount), _num(price)
            if not amount or not price or amount <= 0 or price <= 0:
                continue
            size = amount * price
            if size < min_usd:
                continue
            parsed.append({"kind": kind, "size_usd": size, "price": price})
        if not parsed:
            continue
        mid = _median([p["price"] for p in parsed])
        for p in parsed:
            impact = p["price"] / mid - 1.0
            if p["kind"] == "sell":
                # Selling prints below the mid. For cost purposes the magnitude
                # is what the seller pays, so flip it positive.
                impact = -impact
            if impact < 0:
                # A buy below mid is arbitrage or a stale print, not depth.
                continue
            out.append({"size_usd": p["size_usd"], "impact": impact, "kind": p["kind"]})
    return out


def _amount_and_price(trade, base_address):
    """Return (token amount, usd price per token) for the leg holding ``base_address``."""
    from_addr = trade.get("from_token_address") or ""
    to_addr = trade.get("to_token_address") or ""
    if from_addr == base_address:
        return trade.get("from_token_amount"), trade.get("price_from_in_usd")
    if to_addr == base_address:
        return trade.get("to_token_amount"), trade.get("price_to_in_usd")
    return None, None


def fit_from_trades(samples, fee=DEFAULT_FEE):
    """Least squares ``impact = intercept + slope * size`` over size buckets.

    Fitting every fill directly is dominated by noise: a $12 trade and a $4,000
    trade sit three orders of magnitude apart, and one lucky print at size turns
    the slope negative. So fills are grouped into log-spaced size buckets, each
    bucket contributes its median impact, and the line is fit through the bucket
    medians weighted by how many fills are in them. That is the same estimator
    with the leverage of any single outlier removed.

    Returns ``None`` when the tape cannot support a line at all: fewer than
    ``MIN_TRADES_FOR_FIT`` fills, fewer than three populated buckets, or a
    non-positive slope.
    """
    rows = [s for s in samples if s.get("size_usd", 0) > 0 and s.get("impact", -1) >= 0]
    if len(rows) < MIN_TRADES_FOR_FIT:
        return None

    buckets = _bucket(rows)
    if len(buckets) < 3:
        return None

    # Weighted least squares through (bucket median size, bucket median impact).
    n = float(sum(b["n"] for b in buckets))
    sx = sum(b["n"] * b["size"] for b in buckets)
    sy = sum(b["n"] * b["impact"] for b in buckets)
    sxx = sum(b["n"] * b["size"] ** 2 for b in buckets)
    sxy = sum(b["n"] * b["size"] * b["impact"] for b in buckets)
    denom = n * sxx - sx * sx
    if denom <= 0:
        return None
    slope = (n * sxy - sx * sy) / denom
    intercept = (sy - slope * sx) / n
    if slope <= 0:
        return None
    intercept = max(fee, min(intercept, 0.05))

    residual = sum(b["n"] * (b["impact"] - (intercept + slope * b["size"])) ** 2 for b in buckets)
    ss_tot = sum(b["n"] * (b["impact"] - sy / n) ** 2 for b in buckets)
    r2 = 1.0 - residual / ss_tot if ss_tot > 0 else 0.0
    return {
        "method": "measured",
        "intercept": intercept,
        "slope": slope,
        "samples": len(rows),
        "buckets": len(buckets),
        "r2": max(0.0, min(1.0, r2)),
        "max_size": max(r["size_usd"] for r in rows),
    }


def _bucket(rows, max_buckets=6):
    """Log-spaced size buckets, each summarised by its median size and impact."""
    import math

    sizes = sorted(r["size_usd"] for r in rows)
    lo, hi = sizes[0], sizes[-1]
    if hi <= lo:
        return []
    edges = []
    steps = min(max_buckets, max(3, int(round(math.log10(hi / lo) * 2)) + 1))
    ratio = (hi / lo) ** (1.0 / steps)
    edge = lo
    for _ in range(steps):
        edges.append(edge)
        edge *= ratio
    edges.append(hi)

    buckets = []
    for i in range(len(edges) - 1):
        left, right = edges[i], edges[i + 1]
        members = [r for r in rows if (left <= r["size_usd"] < right) or (i == len(edges) - 2 and r["size_usd"] == right)]
        if len(members) < 3:
            continue
        buckets.append({
            "n": len(members),
            "size": _median([m["size_usd"] for m in members]),
            "impact": _median([m["impact"] for m in members]),
        })
    return buckets


def _median(values):
    values = sorted(values)
    n = len(values)
    if not n:
        return 0.0
    mid = n // 2
    if n % 2:
        return values[mid]
    return 0.5 * (values[mid - 1] + values[mid])


def model_from_reserves(reserve_usd, fee=DEFAULT_FEE, samples=0):
    """Constant-product approximation: pushing ``S`` into one side of a pool
    with ``R`` total reserve moves the price by about ``S / (R / 2)``."""
    reserve_usd = _num(reserve_usd) or 0.0
    if reserve_usd <= 0:
        return None
    return {
        "method": "estimated",
        "intercept": fee,
        "slope": 1.0 / (reserve_usd / 2.0),
        "samples": samples,
        "r2": None,
        "max_size": 0.0,
    }


def choose_estimator(samples, reserve_usd, min_r2=0.2):
    """Pick the best estimator the data actually supports.

    Three cases, in order:

    ``measured``  - the tape supports a line (enough fills, three size buckets,
                    positive slope, r2 above ``min_r2``). Best case.
    ``blended``   - there are enough fills to measure the *floor* (fees and
                    spread, which show up at the smallest sizes) but not enough
                    shape to measure how it grows. The floor is observed, the
                    slope comes from pool depth.
    ``estimated`` - nothing usable on the tape; pool depth only.

    Blending matters in practice: on a deep token almost every fill is smaller
    than the fee, so the tape can measure the fee precisely while telling you
    nothing about how a $10k order behaves.
    """
    model = model_from_reserves(reserve_usd, samples=len(samples))
    fit = fit_from_trades(samples)
    if fit and fit.get("r2") is not None and fit["r2"] >= min_r2:
        fit["method"] = "measured"
        return fit
    floor = _measured_floor(samples)
    if model and floor is not None:
        # If the observed floor sits below the pool fee tier, what we measured
        # was noise inside the spread, not a cheaper market. Say so rather than
        # claiming a measurement we do not have.
        source = "measured" if floor > DEFAULT_FEE * 1.25 else "pool_fee"
        return {
            "method": "blended",
            "intercept": max(DEFAULT_FEE, floor) if source == "pool_fee" else floor,
            "slope": model["slope"],
            "samples": len(samples),
            "floor_source": source,
            "r2": None if not fit else fit.get("r2"),
            "max_size": 0.0,
        }
    if model:
        return model
    return fit


def _measured_floor(samples):
    """Median impact of the smallest third of fills: what a tiny order costs."""
    rows = [s for s in samples if s.get("size_usd", 0) > 0 and s.get("impact", -1) >= 0]
    if len(rows) < 8:
        return None
    rows.sort(key=lambda r: r["size_usd"])
    tiny = rows[: max(3, len(rows) // 3)]
    floor = _median([r["impact"] for r in tiny])
    return max(DEFAULT_FEE, min(floor, 0.05))


def cost_of(size_usd, estimator):
    """Relative cost of a single leg of ``size_usd`` (0.05 = 5 cents per dollar)."""
    if size_usd <= 0 or not estimator:
        return 0.0
    return max(0.0, estimator["intercept"] + estimator["slope"] * size_usd)


def round_trip(size_usd, estimator):
    """Buy ``size_usd`` worth, then sell exactly what you got.

    Returns the two leg costs and the total, in relative and absolute terms.
    Composition is exactly ``1 - (1 - buy)(1 - sell)`` rather than ``buy + sell``
    so the arithmetic never claims more than 100%.
    """
    buy = min(cost_of(size_usd, estimator), 0.95)
    received = size_usd * (1.0 - buy)
    sell = min(cost_of(received, estimator), 0.95)
    back = received * (1.0 - sell)
    lost = size_usd - back
    return {
        "in_usd": round(size_usd, 2),
        "buy_cost": round(buy, 6),
        "sell_cost": round(sell, 6),
        "total_cost": round(lost / size_usd, 6) if size_usd > 0 else 0.0,
        "out_usd": round(back, 2),
        "lost_usd": round(lost, 2),
    }


BANDS = (
    (0.01, "cheap", "a rounding error. you can move this size without being punished."),
    (0.03, "fine", "normal. the pool is deep enough for this order."),
    (0.08, "expensive", "it costs real money to leave. size matters here."),
    (0.20, "brutal", "half of what you lose is the round trip. you have to be right twice."),
    (1.01, "exit problem", "there is no exit at this size. you are the liquidity."),
)


def band_for(total_cost):
    for ceiling, name, line in BANDS:
        if total_cost <= ceiling:
            return {"name": name, "line": line}
    return {"name": BANDS[-1][1], "line": BANDS[-1][2]}


def scenarios(estimator, amounts):
    return [round_trip(amount, estimator) for amount in amounts]
