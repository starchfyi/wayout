"""A frozen set of real reports, so the tool still answers without a key.

The onchain endpoints this product is built on are a paid CoinGecko surface. A
judge with no API key should still be able to run the thing and see a real
answer, so a handful of reports are captured once and shipped in
``data/snapshot.json``. The server falls back to them only when upstream fails,
and every report served this way is labelled with its age.
"""

from __future__ import annotations

import json
import os
import time

DEFAULT_PATH = os.path.join("data", "snapshot.json")

# Chosen to span the whole range the tool is for: deep majors, a mid-cap, a
# thin new pool. Amounts are the sizes each one is interesting at.
TOKENS = (
    ("bonk", 2000),
    ("wif", 2000),
    ("jup", 5000),
    ("trump", 5000),
    ("pengu", 500),
    ("usdc", 10000),
    # a token small enough that the answer is "do not": kept in the snapshot so
    # the demo and the fallback both show the top of the range
    ("6XEE4YaxNArfMdh9KMqen9UgpwuMSCydY2mB5o31pump", 500),
)


def build(client=None, amounts=TOKENS, path=DEFAULT_PATH, quiet=False):
    from .cg import CoinGecko
    from .report import analyze

    client = client or CoinGecko()
    tokens = {}
    by_symbol = {}
    for query, amount in amounts:
        resolved = _resolve(query, client)
        if not resolved:
            if not quiet:
                print("skip %s: not found" % query)
            continue
        report = analyze(resolved["address"], amount, client=client)
        if not report.get("ok"):
            if not quiet:
                print("skip %s: %s" % (query, report.get("message")))
            continue
        tokens[resolved["address"]] = report
        if report["token"].get("symbol"):
            by_symbol[report["token"]["symbol"].lower()] = resolved["address"]
        by_symbol[query.lower()] = resolved["address"]
        if not quiet:
            print("ok   %-8s %s" % (query, report["quote"]["in_usd"]))

    snapshot = {
        "built_at": int(time.time()),
        "built_at_iso": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "tokens": tokens,
        "symbols": by_symbol,
    }
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(snapshot, handle, indent=1, sort_keys=True)
    if not quiet:
        print("wrote %s (%d tokens)" % (path, len(tokens)))
    return snapshot


def _resolve(query, client):
    from .serve import resolve_token

    found = resolve_token(query, client)
    if found and found.get("address"):
        return found
    return None


def load(path=DEFAULT_PATH):
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return None


def lookup(snapshot, query):
    """Find a stored report by address or symbol and stamp how old it is."""
    if not snapshot:
        return None
    query = (query or "").strip()
    if not query:
        return None
    tokens = snapshot.get("tokens") or {}
    # Base58 addresses are case sensitive, so try the raw string first and only
    # fold case for the symbol index.
    address = query if query in tokens else (snapshot.get("symbols") or {}).get(query.lower())
    if not address:
        return None
    report = tokens.get(address)
    if not report:
        return None
    out = dict(report)
    age_hours = max(0.0, (time.time() - (snapshot.get("built_at") or 0)) / 3600.0)
    out["served_from"] = "snapshot"
    out["snapshot_age_hours"] = round(age_hours, 1)
    out["snapshot_built_at"] = snapshot.get("built_at_iso")
    return out


if __name__ == "__main__":
    build()
