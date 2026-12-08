import unittest

from wayout.report import analyze, _scenario_amounts, build_flags

ADDR = "TokenAddress1111111111111111111111111111"


class FakeClient:
    auth_mode = "fake"

    def __init__(self, info=None, pools=None, trades=None):
        self._info = info if info is not None else {
            "name": "Thincoin",
            "symbol": "THIN",
            "decimals": 6,
            "holders": {"count": 1234, "distribution_percentage": {"top_10": "62.5"}},
            "mint_authority": "yes",
            "freeze_authority": "no",
            "is_honeypot": "unknown",
        }
        self._pools = pools if pools is not None else [{
            "address": "Pool111",
            "name": "THIN / USDC",
            "reserve_usd": 40_000.0,
            "volume_24h": 500.0,
            "base_price_usd": 0.01,
            "quote_price_usd": 1.0,
            "created_at": "2026-12-07T00:00:00Z",
            "base_token": "solana_" + ADDR,
            "quote_token": "solana_USDC",
        }]
        self._trades = trades if trades is not None else []

    def token_info(self, address):
        return self._info

    def token_pools(self, address, pages=2):
        return self._pools

    def pool_trades(self, address, min_usd=5):
        return self._trades

    def resolve(self, query):
        if (query or "").lower() in ("thin", "thincoin"):
            return {"address": ADDR, "name": "Thincoin", "symbol": "THIN"}
        return None


def fill(kind, size_usd, price, ts="2026-12-08T06:00:00Z"):
    if kind == "buy":
        return {
            "kind": "buy",
            "block_timestamp": ts,
            "from_token_address": "USDC",
            "to_token_address": ADDR,
            "from_token_amount": str(size_usd),
            "to_token_amount": str(size_usd / price),
            "price_from_in_usd": "1",
            "price_to_in_usd": str(price),
        }
    return {
        "kind": "sell",
        "block_timestamp": ts,
        "from_token_address": ADDR,
        "to_token_address": "USDC",
        "from_token_amount": str(size_usd / price),
        "to_token_amount": str(size_usd),
        "price_from_in_usd": str(price),
        "price_to_in_usd": "1",
    }


class AnalyzeTests(unittest.TestCase):
    def test_ok_report_has_quote_scenarios_and_flags(self):
        report = analyze(ADDR, 500, client=FakeClient())
        self.assertTrue(report["ok"])
        self.assertEqual(report["token"]["symbol"], "THIN")
        self.assertAlmostEqual(report["token"]["price_usd"], 0.01)
        self.assertGreater(report["quote"]["total_cost"], 0)
        self.assertLess(report["quote"]["out_usd"], report["quote"]["in_usd"])
        self.assertTrue(report["scenarios"])
        self.assertEqual(report["depth"]["pools"], 1)
        self.assertTrue(any(f["level"] == "warn" for f in report["flags"]))

    def test_no_pools_refuses_to_quote(self):
        report = analyze(ADDR, 500, client=FakeClient(pools=[]))
        self.assertFalse(report["ok"])
        self.assertEqual(report["reason"], "no_liquidity")
        self.assertIn("no onchain pools", report["message"])

    def test_thin_pool_is_warned(self):
        report = analyze(ADDR, 500, client=FakeClient())
        texts = " ".join(f["text"] for f in report["flags"])
        self.assertIn("pool reserve", texts)
        self.assertIn("mint authority", texts)
        self.assertIn("62%", texts)

    def test_honeypot_blocks(self):
        info = {"name": "Trap", "symbol": "TRAP", "is_honeypot": "yes",
                "holders": {"count": 10, "distribution_percentage": {}},
                "mint_authority": "no", "freeze_authority": "no"}
        report = analyze(ADDR, 500, client=FakeClient(info=info))
        self.assertTrue(any(f["level"] == "block" for f in report["flags"]))

    def test_big_order_costs_more_than_small_one(self):
        client = FakeClient()
        small = analyze(ADDR, 100, client=client)["quote"]["total_cost"]
        big = analyze(ADDR, 10_000, client=client)["quote"]["total_cost"]
        self.assertLess(small, big)

    def test_measured_method_when_the_tape_has_shape(self):
        trades = []
        for _ in range(4):
            for size in (50, 100, 200, 400, 800, 1600, 3200, 6400, 12800):
                impact = 0.003 + 0.00002 * size
                trades.append(fill("buy", size, 0.01 * (1 + impact)))
        report = analyze(ADDR, 1000, client=FakeClient(trades=trades))
        self.assertEqual(report["estimator"]["method"], "measured")
        self.assertIsNotNone(report["estimator"]["r2"])

    def test_zero_reserve_pool_is_skipped(self):
        pool = {"address": "P", "name": "X", "reserve_usd": 0, "base_token": "solana_" + ADDR}
        report = analyze(ADDR, 500, client=FakeClient(pools=[pool]))
        self.assertFalse(report["ok"])

    def test_scenario_amounts_include_the_order_size(self):
        amounts = _scenario_amounts(1_000_000, 777)
        self.assertIn(777.0, amounts)
        self.assertTrue(all(a > 0 for a in amounts))
        self.assertLessEqual(len(amounts), 7)

    def test_flags_are_empty_safe(self):
        flags = build_flags({}, [], 10_000_000, 5_000_000,
                            {"method": "measured", "samples": 99, "r2": 0.5})
        self.assertTrue(all(f["text"] for f in flags))


if __name__ == "__main__":
    unittest.main()
