"""Cliente HTTP: circuito, pausa, registro, robots ilegible, presupuesto y clasificación (sin red)."""
import unittest

from tracker.net.http import HttpClient, classify_response
from tracker.net.robots import USER_AGENT

ROBOTS_OK = "User-agent: *\nDisallow: /privado\n"


class FakeNet:
    """Fetcher programable: dict url -> (código, cuerpo, error) o lista de respuestas."""

    def __init__(self, routes):
        self.routes, self.calls = routes, []

    def __call__(self, url, timeout=30):
        self.calls.append(url)
        value = self.routes.get(url, (404, "", ""))
        return value.pop(0) if isinstance(value, list) else value


class Clock:
    def __init__(self):
        self.now, self.sleeps = 1000.0, []

    def time(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


class HttpTests(unittest.TestCase):
    def client(self, routes, **kw):
        clock = Clock()
        net = FakeNet(routes)
        return HttpClient(net, 1.5, kw.pop("budget_s", 480), clock=clock.time, sleeper=clock.sleep), net, clock

    def test_user_agent_is_honest(self):
        self.assertTrue(USER_AGENT.startswith("MacBookPriceTracker/1.0"))
        self.assertNotIn("Mozilla", USER_AGENT)

    def test_robots_checked_before_page_and_logged(self):
        http, net, _ = self.client({"https://a.test/robots.txt": (200, ROBOTS_OK, ""), "https://a.test/x": (200, "hola", "")})
        self.assertTrue(http.get("A", "https://a.test/x").ok)
        self.assertEqual(net.calls, ["https://a.test/robots.txt", "https://a.test/x"])
        self.assertEqual([r.outcome for r in http.log], ["ok", "ok"])

    def test_forbidden_path_is_not_requested(self):
        http, net, _ = self.client({"https://a.test/robots.txt": (200, ROBOTS_OK, "")})
        response = http.get("A", "https://a.test/privado/1")
        self.assertFalse(response.ok)
        self.assertEqual(net.calls, ["https://a.test/robots.txt"])
        self.assertEqual(http.log[-1].outcome, "robots")

    def test_unreadable_robots_means_no_request(self):
        for robots in ((500, "Internal error", ""), (0, "", "curl rc=35")):
            http, net, _ = self.client({"https://a.test/robots.txt": robots})
            self.assertEqual(http.get("A", "https://a.test/x").outcome, "pending")
            self.assertEqual(net.calls, ["https://a.test/robots.txt"])

    def test_missing_robots_404_means_no_rules(self):
        http, net, _ = self.client({"https://a.test/robots.txt": (404, "", ""), "https://a.test/x": (200, "ok", "")})
        self.assertTrue(http.get("A", "https://a.test/x").ok)

    def test_pause_between_requests_to_same_host(self):
        http, _, clock = self.client({"https://a.test/robots.txt": (200, ROBOTS_OK, ""), "https://a.test/1": (200, "a", ""), "https://a.test/2": (200, "b", "")})
        http.get("A", "https://a.test/1")
        http.get("A", "https://a.test/2")
        self.assertGreaterEqual(sum(clock.sleeps), 1.5 * 2 - 0.01)   # robots->1 y 1->2 al menos
        self.assertTrue(all(s <= 1.5 + 1e-9 for s in clock.sleeps))

    def test_crawl_delay_is_respected_when_larger(self):
        robots = "User-agent: *\nCrawl-delay: 5\n"
        http, _, clock = self.client({"https://a.test/robots.txt": (200, robots, ""), "https://a.test/1": (200, "a", ""), "https://a.test/2": (200, "b", "")})
        http.get("A", "https://a.test/1")
        http.get("A", "https://a.test/2")
        self.assertTrue(any(abs(s - 5.0) < 0.01 for s in clock.sleeps))

    def test_circuit_opens_after_antibot_and_no_retry(self):
        routes = {"https://a.test/robots.txt": (200, ROBOTS_OK, ""), "https://a.test/1": (403, "Access Denied awswaf", ""), "https://a.test/2": (200, "x", "")}
        http, net, _ = self.client(routes)
        first = http.get("A", "https://a.test/1")
        self.assertEqual(first.outcome, "blocked")
        second = http.get("A", "https://a.test/2")
        self.assertEqual(second.outcome, "blocked")                    # conserva la causa original del corte
        self.assertFalse(second.ok)
        self.assertNotIn("https://a.test/2", net.calls)
        self.assertEqual(http.log[-1].outcome, "circuit_open")
        self.assertEqual(net.calls.count("https://a.test/1"), 1)       # sin reintentos

    def test_network_error_and_maintenance_cut_the_site(self):
        for body, code, err, expected in (("", 0, "curl rc=7", "error"), ("Site temporairement indisponible", 503, "", "maintenance")):
            http, _, _ = self.client({"https://a.test/robots.txt": (200, ROBOTS_OK, ""), "https://a.test/1": (code, body, err)})
            self.assertEqual(http.get("A", "https://a.test/1").outcome, expected)
            self.assertEqual(http.get("A", "https://a.test/2").outcome, expected)
            self.assertEqual(http.log[-1].outcome, "circuit_open")

    def test_http_500_is_error_without_cutting_the_site(self):
        http, _, _ = self.client({"https://a.test/robots.txt": (200, ROBOTS_OK, ""), "https://a.test/1": (500, "boom", ""), "https://a.test/2": (200, "x", "")})
        self.assertEqual(http.get("A", "https://a.test/1").outcome, "error")
        self.assertTrue(http.get("A", "https://a.test/2").ok)

    def test_time_budget(self):
        http, net, clock = self.client({"https://a.test/robots.txt": (200, ROBOTS_OK, ""), "https://a.test/1": (200, "a", "")}, budget_s=10)
        clock.now += 11
        self.assertEqual(http.get("A", "https://a.test/1").outcome, "pending")
        self.assertEqual(net.calls, [])
        self.assertEqual(http.log[-1].outcome, "skipped_budget")

    def test_repeated_get_uses_cache(self):
        http, net, _ = self.client({"https://a.test/robots.txt": (200, ROBOTS_OK, ""), "https://a.test/1": (200, "a", "")})
        http.get("A", "https://a.test/1")
        http.get("B", "https://a.test/1")
        self.assertEqual(net.calls.count("https://a.test/1"), 1)

    def test_classify(self):
        self.assertIsNone(classify_response(200, "<html>precio</html>"))
        self.assertEqual(classify_response(202, "")[0], "blocked")
        self.assertEqual(classify_response(429, "slow down")[0], "blocked")
        self.assertEqual(classify_response(200, "Please enable JS and disable any ad blocker")[0], "blocked")
        self.assertEqual(classify_response(404, "nada")[0], "error")


if __name__ == "__main__":
    unittest.main()
