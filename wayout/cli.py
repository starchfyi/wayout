"""Command line: one token in, one exit-cost report out.

    python3 -m wayout.cli BONK
    python3 -m wayout.cli <address> --amount 2000 --json

This is the path the README tells a judge to run, so it has to work with nothing
but python3: no packages, no build step.
"""

from __future__ import annotations

import argparse
import json
import sys

from .cg import CoinGecko
from .report import analyze
from .serve import resolve_token


def _line(report):
    token = report["token"]
    quote = report["quote"]
    est = report["estimator"]
    out = []
    out.append("%s (%s)" % (token.get("name") or "unknown", token.get("symbol") or "?"))
    out.append("  depth      %s across %d pools" % (_money(report["depth"]["reserve_usd"]), report["depth"]["pools"]))
    if est["method"] == "measured":
        out.append("  slippage   measured from %d real fills (r2 %.2f)" % (est["samples"], est["r2"] or 0))
    elif est["method"] == "blended":
        fee_word = "fee measured from %d real fills" % est["samples"] if est.get("floor_source") == "measured" else "fee tier assumed"
        out.append("  slippage   %s, depth of the order modelled from reserves" % fee_word)
    else:
        out.append("  slippage   modelled from pool depth (%d usable fills)" % est["samples"])
    out.append("")
    out.append("  in         ${:,.2f}".format(quote["in_usd"]))
    out.append("  out        ${:,.2f}".format(quote["out_usd"]))
    out.append("  cost       ${:,.2f}  ({:.1f}%)".format(quote["lost_usd"], quote["total_cost"] * 100))
    out.append("  verdict    %s - %s" % (report["band"]["name"], report["band"]["line"]))
    out.append("")
    out.append("  size        out")
    for scenario in report["scenarios"]:
        side = "  <-- this order" if abs(scenario["in_usd"] - quote["in_usd"]) < 0.01 else ""
        out.append("  ${:<9s} ${:<11s} {:5.1f}%{}".format(
            "{:,.0f}".format(scenario["in_usd"]),
            "{:,.2f}".format(scenario["out_usd"]),
            scenario["total_cost"] * 100,
            side,
        ))
    out.append("")
    for flag in report["flags"]:
        out.append("  [%s] %s" % (flag["level"], flag["text"]))
    return "\n".join(out)


def _money(value):
    if value is None:
        return "unknown"
    if value >= 1_000_000:
        return "$%.1fm" % (value / 1_000_000.0)
    if value >= 1_000:
        return "$%.0fk" % (value / 1_000.0)
    return "$%.0f" % value


def main(argv=None):
    parser = argparse.ArgumentParser(description="what it costs to get out of a solana token")
    parser.add_argument("token", help="solana token address or symbol")
    parser.add_argument("--amount", type=float, default=500.0, help="position size in usd (default 500)")
    parser.add_argument("--json", action="store_true", help="print the full report as json")
    args = parser.parse_args(argv)

    client = CoinGecko()
    resolved = resolve_token(args.token, client)
    if not resolved:
        print("could not resolve that token on solana", file=sys.stderr)
        return 2
    report = analyze(resolved["address"], args.amount, client=client)
    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
        return 0 if report.get("ok") else 1
    if not report.get("ok"):
        print(report.get("message") or "no quote available", file=sys.stderr)
        return 1
    print(_line(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
