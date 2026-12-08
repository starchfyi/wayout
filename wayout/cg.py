"""Thin CoinGecko client: cache on disk, never log the key.

The key is read from ``COINGECKO_API_KEY`` or, in this deployment, from
``~/.starch-accounts/coingecko``. Only the resulting *data* is ever written
to the cache; the key appears in one request header and nowhere else.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request

PRO_BASE = "https://pro-api.coingecko.com/api/v3"
PUBLIC_BASE = "https://api.coingecko.com/api/v3"
KEY_FILE = os.path.expanduser("~/.starch-accounts/coingecko")
DEFAULT_CACHE = os.path.join("data", "cache")


def load_api_key():
    key = os.environ.get("COINGECKO_API_KEY") or os.environ.get("CG_KEY")
    if key and key.strip():
        return key.strip()
    try:
        with open(KEY_FILE, "r", encoding="utf-8") as handle:
            key = handle.read().strip()
        return key or None
    except OSError:
        return None


class CoinGecko:
    def __init__(self, cache_dir=DEFAULT_CACHE, cache_ttl=300, key=None, timeout=25):
        self.key = key if key is not None else load_api_key()
        self.cache_dir = cache_dir
        self.cache_ttl = cache_ttl
        self.timeout = timeout
        self.base = PRO_BASE if self.key else PUBLIC_BASE
        self.auth_mode = "pro" if self.key else "public"

    # ---------------------------------------------------------------- transport
    def _cache_path(self, path):
        digest = hashlib.sha256(path.encode("utf-8")).hexdigest()[:32]
        return os.path.join(self.cache_dir, digest + ".json")

    def _cached(self, path, ttl):
        try:
            with open(self._cache_path(path), "r", encoding="utf-8") as handle:
                entry = json.load(handle)
            if time.time() - entry.get("stored", 0) <= ttl:
                return entry.get("body")
        except (OSError, ValueError):
            pass
        return None

    def _store(self, path, body):
        try:
            os.makedirs(self.cache_dir, exist_ok=True)
            tmp = self._cache_path(path) + ".tmp"
            with open(tmp, "w", encoding="utf-8") as handle:
                json.dump({"stored": time.time(), "body": body}, handle)
            os.replace(tmp, self._cache_path(path))
        except OSError:
            pass

    def get(self, path, params=None, ttl=None, allow_miss=False):
        """GET ``path`` with caching. Returns None when ``allow_miss`` and the call dies."""
        query = ""
        if params:
            query = "?" + urllib.parse.urlencode(params)
        full = path + query
        if ttl is None:
            ttl = self.cache_ttl
        if ttl > 0:
            hit = self._cached(full, ttl)
            if hit is not None:
                return hit
        url = self.base + full
        req = urllib.request.Request(url, headers={"accept": "application/json"})
        if self.key:
            req.add_header("x-cg-pro-api-key", self.key)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                body = json.loads(resp.read().decode("utf-8"))
        except (urllib.error.URLError, urllib.error.HTTPError, ValueError, TimeoutError):
            if allow_miss:
                return self._cached(full, ttl=max(ttl, 86400))
            raise
        self._store(full, body)
        return body

    # ------------------------------------------------------------------ queries
    def token_info(self, address):
        try:
            body = self.get("/onchain/networks/solana/tokens/%s/info" % address, ttl=600)
            return (body or {}).get("data", {}).get("attributes")
        except Exception:
            return None

    def token_pools(self, address, pages=2):
        pools = []
        for page in range(1, pages + 1):
            try:
                body = self.get(
                    "/onchain/networks/solana/tokens/%s/pools" % address,
                    params={"page": page, "sort": "h24_volume_usd_liquidity_desc"},
                    ttl=300,
                )
            except Exception:
                break
            rows = (body or {}).get("data") or []
            if not rows:
                break
            for row in rows:
                attrs = row.get("attributes") or {}
                pools.append({
                    "address": attrs.get("address"),
                    "name": attrs.get("name"),
                    "reserve_usd": _num(attrs.get("reserve_in_usd")),
                    "volume_24h": _num((attrs.get("volume_usd") or {}).get("h24")),
                    "base_price_usd": _num(attrs.get("base_token_price_usd")),
                    "quote_price_usd": _num(attrs.get("quote_token_price_usd")),
                    "created_at": attrs.get("pool_created_at"),
                    "base_token": ((row.get("relationships") or {}).get("base_token") or {}).get("data", {}).get("id"),
                    "quote_token": ((row.get("relationships") or {}).get("quote_token") or {}).get("data", {}).get("id"),
                })
        return [p for p in pools if p.get("address")]

    def pool_trades(self, pool_address, min_usd=5):
        try:
            body = self.get(
                "/onchain/networks/solana/pools/%s/trades" % pool_address,
                params={"trade_volume_in_usd_greater_than": int(min_usd)},
                ttl=300,
            )
            return [row.get("attributes") or {} for row in (body or {}).get("data") or []]
        except Exception:
            return []

    def resolve(self, query):
        """Turn a symbol or name into ``{address, name, symbol}`` on Solana.

        Goes through the coin search (which is ranked by market cap, so the real
        token beats its impostors) and then asks for that coin's Solana platform
        address. The onchain pool search is only a fallback, because it happily
        returns a fake with more liquidity than the real thing.
        """
        candidates = []
        try:
            body = self.get("/search", params={"query": query}, ttl=86400)
            candidates = (body or {}).get("coins") or []
        except Exception:
            candidates = []

        for coin in candidates[:5]:
            coin_id = coin.get("id")
            if not coin_id:
                continue
            platforms = self._platforms(coin_id)
            address = (platforms or {}).get("solana")
            if address:
                return {"address": address, "name": coin.get("name"), "symbol": coin.get("symbol")}
        return self._resolve_from_pools(query)

    def _platforms(self, coin_id):
        try:
            body = self.get(
                "/coins/%s" % coin_id,
                params={
                    "localization": "false",
                    "tickers": "false",
                    "market_data": "false",
                    "community_data": "false",
                    "developer_data": "false",
                },
                ttl=86400,
            )
            return (body or {}).get("platforms") or {}
        except Exception:
            return {}

    def _resolve_from_pools(self, query):
        try:
            body = self.get(
                "/onchain/search/pools",
                params={"query": query, "network": "solana", "page": 1},
                ttl=3600,
            )
        except Exception:
            return None
        best = None
        for row in (body or {}).get("data") or []:
            attrs = row.get("attributes") or {}
            base = (((row.get("relationships") or {}).get("base_token") or {}).get("data") or {}).get("id") or ""
            if not base.startswith("solana_"):
                continue
            reserve = _num(attrs.get("reserve_in_usd")) or 0.0
            if best is None or reserve > best[0]:
                name = (attrs.get("name") or "").split("/")[0].strip()
                best = (reserve, {
                    "address": base[len("solana_"):],
                    "name": name or query,
                    "symbol": (name or query).upper(),
                })
        return best[1] if best else None

    def coin_market(self, coingecko_id):
        try:
            body = self.get(
                "/coins/markets",
                params={"vs_currency": "usd", "ids": coingecko_id},
                ttl=300,
            )
            return (body or [None])[0]
        except Exception:
            return None


def _num(value):
    try:
        if value is None:
            return None
        return float(value)
    except (TypeError, ValueError):
        return None
