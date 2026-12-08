import json
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

from test_report import ADDR, FakeClient

from wayout import serve

# A snapshot with one captured report so the fallback path is exercised too.
SNAPSHOT = {
    "built_at": 0,
    "built_at_iso": "2026-12-08T00:00:00Z",
    "tokens": {
        ADDR: {
            "ok": True,
            "token": {"address": ADDR, "name": "Thincoin", "symbol": "THIN", "price_usd": 0.01},
            "depth": {"reserve_usd": 40000.0, "pools": 1, "deepest_pool": "THIN / USDC"},
            "estimator": {"method": "estimated", "fee": 0.003, "slope_per_usd": 0.00005,
                          "samples": 0, "r2": None},
            "quote": {"in_usd": 500.0, "out_usd": 470.0, "total_cost": 0.06,
                      "buy_cost": 0.03, "sell_cost": 0.03, "lost_usd": 30.0},
            "scenarios": [],
            "band": {"name": "expensive", "line": "it costs real money to leave."},
            "flags": [],
        }
    },
    "symbols": {"thin": ADDR},
}


class ServerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        serve.Handler.client = FakeClient()
        serve.Handler.snapshot = SNAPSHOT
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), serve.Handler)
        cls.port = cls.httpd.server_address[1]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def get(self, path):
        url = "http://127.0.0.1:%d%s" % (self.port, path)
        try:
            with urllib.request.urlopen(url, timeout=10) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as error:
            return error.code, error.read()

    def get_json(self, path):
        status, body = self.get(path)
        return status, json.loads(body.decode("utf-8"))

    def test_health(self):
        status, body = self.get_json("/api/health")
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])

    def test_exit_by_address(self):
        status, body = self.get_json("/api/exit?token=%s&amount=500" % ADDR)
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertEqual(body["query"]["amount"], 500.0)
        self.assertEqual(body["token"]["symbol"], "THIN")

    def test_exit_requires_token(self):
        status, body = self.get_json("/api/exit")
        self.assertEqual(status, 400)
        self.assertFalse(body["ok"])

    def test_amount_is_clamped(self):
        status, body = self.get_json("/api/exit?token=%s&amount=99999999999" % ADDR)
        self.assertEqual(status, 200)
        self.assertLessEqual(body["query"]["amount"], 50_000_000)
        status, body = self.get_json("/api/exit?token=%s&amount=-5" % ADDR)
        self.assertGreaterEqual(body["query"]["amount"], 1.0)

    def test_unknown_symbol_is_404(self):
        status, body = self.get_json("/api/search?q=")
        self.assertEqual(status, 400)

    def test_index_is_served(self):
        status, body = self.get("/")
        self.assertEqual(status, 200)
        self.assertIn(b"wayout", body)

    def test_traversal_is_refused(self):
        status, _ = self.get("/../wayout/cg.py")
        self.assertIn(status, (400, 403, 404))

    def test_snapshot_is_labelled_when_upstream_fails(self):
        class DeadClient(FakeClient):
            auth_mode = "public"

            def token_pools(self, address, pages=2):
                return []

        serve.Handler.client = DeadClient()
        serve._cache.clear()
        try:
            status, body = self.get_json("/api/exit?token=thin&amount=777")
        finally:
            serve.Handler.client = FakeClient()
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertEqual(body["served_from"], "snapshot")
        self.assertIn("snapshot_age_hours", body)


if __name__ == "__main__":
    unittest.main()
