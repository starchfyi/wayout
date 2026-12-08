"""HTTP surface: static files plus two JSON endpoints.

Deliberately stdlib only. ``ThreadingHTTPServer`` + a bounded in-process cache is
enough for a tool that answers one question, and it means the judge can run this
from the README with no install step.
"""

from __future__ import annotations

import json
import os
import re
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .cg import CoinGecko
from .report import analyze
from . import snapshot as snapmod

WEB_ROOT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web")
ADDRESS_RE = re.compile(r"^[1-9A-HJ-NP-Za-km-z]{32,44}$")

_cache = {}
_lock = threading.Lock()
CACHE_TTL = 120.0


def _cached(key, fn):
    import time
    now = time.time()
    with _lock:
        hit = _cache.get(key)
        if hit and now - hit[0] < CACHE_TTL:
            return hit[1]
    value = fn()
    with _lock:
        _cache[key] = (now, value)
        if len(_cache) > 256:
            oldest = sorted(_cache.items(), key=lambda kv: kv[1][0])[:64]
            for k, _ in oldest:
                _cache.pop(k, None)
    return value


def resolve_token(query, client):
    query = (query or "").strip()
    if ADDRESS_RE.match(query):
        return {"address": query}
    if not query:
        return None
    found = client.resolve(query)
    if not found:
        return None
    return {"address": found["address"], "name": found.get("name"), "symbol": found.get("symbol")}


class Handler(BaseHTTPRequestHandler):
    client = None
    snapshot = None

    def log_message(self, fmt, *args):  # quieter logs, never dump query strings at info
        return

    def _send(self, code, body, content_type="application/json; charset=utf-8"):
        payload = body if isinstance(body, bytes) else body.encode("utf-8")
        self.send_response(code)
        self.send_header("content-type", content_type)
        self.send_header("content-length", str(len(payload)))
        self.send_header("cache-control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(payload)
        except BrokenPipeError:
            pass

    def _json(self, code, obj):
        self._send(code, json.dumps(obj, ensure_ascii=False))

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        params = urllib.parse.parse_qs(parsed.query)

        if path == "/api/exit":
            return self._exit(params)
        if path == "/api/search":
            return self._search(params)
        if path in ("/api/health", "/health"):
            return self._json(200, {"ok": True, "auth": self.client.auth_mode})
        return self._static(path)

    # ------------------------------------------------------------------ routes
    def _exit(self, params):
        token = (params.get("token") or [""])[0]
        try:
            amount = float((params.get("amount") or ["500"])[0])
        except ValueError:
            amount = 500.0
        amount = max(1.0, min(amount, 50_000_000.0))
        if not token:
            return self._json(400, {"ok": False, "message": "pass ?token=<address or symbol>"})

        resolved = resolve_token(token, self.client)
        if not resolved:
            return self._json(404, {"ok": False, "message": "could not resolve that token on solana."})

        address = resolved["address"]
        key = (address, round(amount, 2))

        def run():
            return analyze(address, amount, client=self.client)

        fallback = None
        try:
            report = _cached(key, run)
        except Exception:
            report = {"ok": False, "reason": "upstream_error"}
        if not report.get("ok"):
            fallback = snapmod.lookup(self.snapshot, address)
            if fallback:
                report = fallback
        if not report.get("ok"):
            if report.get("reason") == "upstream_error":
                return self._json(502, {"ok": False, "message": "upstream data unavailable, try again shortly."})
            report = dict(report)
            report["query"] = {"token": token, "amount": amount}
            return self._json(200, report)
        report = dict(report)
        report["query"] = {"token": token, "amount": amount}
        return self._json(200, report)

    def _search(self, params):
        query = (params.get("q") or [""])[0]
        if not query:
            return self._json(400, {"ok": False, "message": "pass ?q="})
        try:
            found = self.client.resolve(query)
        except Exception:
            found = None
        if not found:
            return self._json(404, {"ok": False, "message": "no solana token matched that."})
        return self._json(200, {"ok": True, "token": found})

    def _static(self, path):
        if path == "/":
            path = "/index.html"
        safe = os.path.normpath(path).lstrip("/")
        full = os.path.join(WEB_ROOT, safe)
        if not full.startswith(WEB_ROOT) or not os.path.isfile(full):
            return self._send(404, "not found", "text/plain; charset=utf-8")
        types = {
            ".html": "text/html; charset=utf-8",
            ".js": "text/javascript; charset=utf-8",
            ".css": "text/css; charset=utf-8",
            ".svg": "image/svg+xml",
            ".png": "image/png",
            ".webmanifest": "application/manifest+json",
        }
        ext = os.path.splitext(full)[1].lower()
        with open(full, "rb") as handle:
            body = handle.read()
        return self._send(200, body, types.get(ext, "application/octet-stream"))


def serve(host="127.0.0.1", port=9722, client=None, snapshot_path=snapmod.DEFAULT_PATH):
    Handler.client = client or CoinGecko()
    Handler.snapshot = snapmod.load(snapshot_path)
    httpd = ThreadingHTTPServer((host, port), Handler)
    print("wayout listening on http://%s:%d (api=%s, snapshot=%s)" % (
        host, port, Handler.client.auth_mode,
        "yes" if Handler.snapshot else "no",
    ))
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


if __name__ == "__main__":
    serve()
