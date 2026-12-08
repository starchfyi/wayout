import unittest

from wayout import depth


def trade(kind, size_usd, price, from_addr="TOKEN", to_addr="USDC"):
    """Build one raw trade row shaped like the Coingecko onchain payload."""
    if kind == "buy":
        # buying the token: the token is the 'to' leg
        return {
            "kind": "buy",
            "from_token_address": to_addr,
            "to_token_address": from_addr,
            "from_token_amount": str(size_usd / 1.0),
            "to_token_amount": str(size_usd / price),
            "price_from_in_usd": "1.0",
            "price_to_in_usd": str(price),
        }
    return {
        "kind": "sell",
        "from_token_address": from_addr,
        "to_token_address": to_addr,
        "from_token_amount": str(size_usd / price),
        "to_token_amount": str(size_usd / 1.0),
        "price_from_in_usd": str(price),
        "price_to_in_usd": "1.0",
    }


class ModelTests(unittest.TestCase):
    def test_reserve_model_is_size_over_half_reserve(self):
        est = depth.model_from_reserves(1_000_000)
        self.assertAlmostEqual(est["slope"], 2.0 / 1_000_000, places=12)
        self.assertAlmostEqual(depth.cost_of(1000, est), 0.003 + 0.002, places=6)

    def test_no_reserve_means_no_model(self):
        self.assertIsNone(depth.model_from_reserves(0))
        self.assertIsNone(depth.model_from_reserves(None))

    def test_cost_never_negative(self):
        est = {"intercept": 0.01, "slope": 0.0}
        self.assertEqual(depth.cost_of(0, est), 0.0)
        self.assertEqual(depth.cost_of(-5, est), 0.0)

    def test_round_trip_composes_rather_than_adds(self):
        est = {"intercept": 0.5, "slope": 0.0}
        q = depth.round_trip(1000, est)
        # 50% each way leaves a quarter, not zero: 1000 * 0.5 * 0.5
        self.assertAlmostEqual(q["out_usd"], 250.0, places=2)
        self.assertAlmostEqual(q["total_cost"], 0.75, places=6)

    def test_round_trip_is_monotonic_in_size(self):
        est = depth.model_from_reserves(1_000_000)
        small = depth.round_trip(100, est)["total_cost"]
        big = depth.round_trip(10_000, est)["total_cost"]
        self.assertLess(small, big)

    def test_bands_have_edges_in_order(self):
        self.assertEqual(depth.band_for(0.005)["name"], "cheap")
        self.assertEqual(depth.band_for(0.02)["name"], "fine")
        self.assertEqual(depth.band_for(0.05)["name"], "expensive")
        self.assertEqual(depth.band_for(0.15)["name"], "brutal")
        self.assertEqual(depth.band_for(0.9)["name"], "exit problem")


class TradeNormalisationTests(unittest.TestCase):
    def test_median_price_is_the_reference_not_the_live_spot(self):
        # five buys at the middle and one 10% above it: the big print is measured
        # against the window's median, not against a live price quoted later
        rows = [trade("buy", 100, 2.00) for _ in range(5)] + [trade("buy", 10_000, 2.20)]
        samples = depth.usable_trades([("TOKEN", rows)])
        self.assertEqual(len(samples), 6)
        big = [s for s in samples if s["size_usd"] > 5000][0]
        self.assertAlmostEqual(big["impact"] / 0.10, 1.0, delta=0.02)

    def test_sells_print_below_mid_and_are_counted_as_positive_cost(self):
        rows = [trade("buy", 100, 2.00), trade("buy", 100, 2.00),
                trade("buy", 100, 2.00), trade("sell", 5_000, 1.90)]
        samples = depth.usable_trades([("TOKEN", rows)])
        sell = [s for s in samples if s["kind"] == "sell"][0]
        self.assertGreater(sell["impact"], 0.0)
        self.assertAlmostEqual(sell["impact"] / 0.05, 1.0, delta=0.05)

    def test_rows_without_the_token_are_dropped(self):
        other = trade("buy", 100, 2.0, from_addr="SOMETHING", to_addr="ELSE")
        self.assertEqual(depth.usable_trades([("TOKEN", [other])]), [])

    def test_dust_is_dropped(self):
        rows = [trade("buy", 0.4, 2.0)]
        self.assertEqual(depth.usable_trades([("TOKEN", rows)]), [])


class FitTests(unittest.TestCase):
    def _samples(self, slope, intercept, sizes):
        return [{"size_usd": s, "impact": intercept + slope * s, "kind": "buy"} for s in sizes]

    def test_recovers_a_known_line(self):
        sizes = [50, 100, 200, 400, 800, 1600, 3200, 6400] * 3
        samples = self._samples(0.00002, 0.003, sizes)
        fit = depth.fit_from_trades(samples)
        self.assertIsNotNone(fit)
        self.assertAlmostEqual(fit["slope"], 0.00002, places=8)
        self.assertAlmostEqual(fit["intercept"], 0.003, places=5)
        self.assertGreater(fit["r2"], 0.99)

    def test_refuses_to_fit_noise(self):
        sizes = [100, 110, 120, 130]
        samples = [{"size_usd": s, "impact": 0.004 - (s - 100) * 0.0005, "kind": "buy"} for s in sizes]
        self.assertIsNone(depth.fit_from_trades(samples))

    def test_too_few_fills_is_not_a_fit(self):
        samples = self._samples(0.0001, 0.003, [100, 500, 1000])
        self.assertIsNone(depth.fit_from_trades(samples))

    def test_intercept_is_floored_at_the_pool_fee(self):
        sizes = [100, 200, 400, 800, 1600, 3200, 6400, 12800] * 2
        samples = self._samples(0.00005, -0.004, sizes)
        fit = depth.fit_from_trades(samples)
        self.assertIsNotNone(fit)
        self.assertGreaterEqual(fit["intercept"], depth.DEFAULT_FEE)


class EstimatorChoiceTests(unittest.TestCase):
    def test_clean_tape_is_measured(self):
        sizes = [100, 200, 400, 800, 1600, 3200, 6400] * 3
        samples = [{"size_usd": s, "impact": 0.003 + 0.00003 * s, "kind": "buy"} for s in sizes]
        est = depth.choose_estimator(samples, 500_000)
        self.assertEqual(est["method"], "measured")

    def test_thin_tape_falls_back_to_depth(self):
        est = depth.choose_estimator([], 500_000)
        self.assertEqual(est["method"], "estimated")
        self.assertAlmostEqual(est["slope"], 2.0 / 500_000, places=12)

    def test_noisy_tape_blends_measured_fee_with_modelled_depth(self):
        # fills exist but the size/impact relation is flat noise
        sizes = [50, 90, 120, 200, 260, 400, 700, 1100, 2200, 4000, 6000, 9000]
        samples = []
        for i, s in enumerate(sizes):
            samples.append({"size_usd": s, "impact": 0.0032 + (0.0004 if i % 2 else -0.0004), "kind": "buy"})
        est = depth.choose_estimator(samples, 2_000_000)
        self.assertIn(est["method"], ("blended", "measured"))
        self.assertLess(depth.cost_of(1000, est), 0.02)


if __name__ == "__main__":
    unittest.main()
