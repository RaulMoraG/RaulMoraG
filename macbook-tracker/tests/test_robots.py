"""robots.txt: agrupación, comodines, empate, crawl-delay y robots ilegible."""
import unittest

from support import FIXTURES
from tracker.net.offline import read_text_file
from tracker.net.robots import USER_AGENT, decide, parse_robots


class RobotsTests(unittest.TestCase):
    def test_consecutive_user_agents_share_group(self):
        text = "User-agent: GPTBot\nUser-agent: macbookpricetracker\nDisallow: /privado\n\nUser-agent: *\nDisallow: /\n"
        groups = parse_robots(text)
        self.assertEqual(len(groups), 2)
        self.assertEqual(groups[0].agents, ["gptbot", "macbookpricetracker"])
        self.assertTrue(decide(groups, "/publico").allowed)          # nuestro grupo manda, no el comodín
        self.assertFalse(decide(groups, "/privado/x").allowed)

    def test_rules_after_other_group_do_not_leak(self):
        # Bug histórico: agrupar mal hacía que las reglas de un grupo se aplicaran a otro.
        text = "User-agent: Amazonbot\nDisallow: /\nUser-agent: *\nDisallow: /admin\n"
        groups = parse_robots(text)
        self.assertTrue(decide(groups, "/producto").allowed)
        self.assertFalse(decide(groups, "/admin/x").allowed)

    def test_wildcards_and_end_anchor(self):
        groups = parse_robots("User-agent: *\nDisallow: /*?order=\nDisallow: /*.pdf$\n")
        self.assertFalse(decide(groups, "/lista?order=asc").allowed)
        self.assertFalse(decide(groups, "/doc/a.pdf").allowed)
        self.assertTrue(decide(groups, "/doc/a.pdf.html").allowed)
        self.assertTrue(decide(groups, "/lista?page=2").allowed)

    def test_longest_rule_wins_and_tie_is_allow(self):
        groups = parse_robots("User-agent: *\nDisallow: /a\nAllow: /a/b\nDisallow: /c\nAllow: /c\n")
        self.assertTrue(decide(groups, "/a/b/x").allowed)
        self.assertFalse(decide(groups, "/a/z").allowed)
        self.assertTrue(decide(groups, "/c/x").allowed)               # empate de longitud: Allow

    def test_crawl_delay_and_empty_disallow(self):
        decision = decide(parse_robots("User-agent: *\nCrawl-delay: 4\nDisallow:\n"), "/x")
        self.assertTrue(decision.allowed)
        self.assertEqual(decision.crawl_delay, 4.0)

    def test_comments_and_case_insensitive_directives(self):
        groups = parse_robots("# cabecera\nUSER-AGENT: *  # todos\nDISALLOW: /x # no\n")
        self.assertFalse(decide(groups, "/x").allowed)

    def test_real_cashconverters_forbids_internal_search_but_allows_category(self):
        groups = parse_robots(read_text_file(FIXTURES / "real/robots_cashconverters.txt.gz"))
        self.assertFalse(decide(groups, "/fr/recherche?controller=search&s=macbook", USER_AGENT.lower()).allowed)
        self.assertFalse(decide(groups, "/fr/135-ordinateurs-portables?order=product.price.asc", USER_AGENT.lower()).allowed)
        self.assertTrue(decide(groups, "/fr/135-ordinateurs-portables?page=2", USER_AGENT.lower()).allowed)

    def test_real_robots_allow_paths_we_request(self):
        for name, path in (("apple", "/be-fr/shop/buy-mac/macbook-air"), ("coolblue", "/fr/ordinateurs-portables/apple-macbook/apple-macbook-pro"),
                           ("mediamarkt", "/fr/category/macbook-air-0402.html")):
            groups = parse_robots(read_text_file(FIXTURES / ("real/robots_%s.txt.gz" % name)))
            self.assertTrue(decide(groups, path).allowed, name)


if __name__ == "__main__":
    unittest.main()
