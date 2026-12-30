"""Cada scraper contra su fixture, con los valores de paridad del 30/12/2026."""
import unittest

from support import AIR, PRO_M5, PRO_M6, by_variant, fixture_ctx, load_cfg
from tracker.scrapers.apple import AppleScraper, apple_items, bootstrap_prices, latest_chip
from tracker.scrapers.base import ScrapeContext
from tracker.scrapers.cashconverters import CashConvertersScraper
from tracker.scrapers.coolblue import CoolblueScraper, visible_prices
from tracker.scrapers.krefel import KrefelScraper
from tracker.scrapers.link_only import LinkOnlyScraper
from tracker.scrapers.mediamarkt import MediaMarktScraper
from tracker.scrapers.official_feed import OfficialFeedScraper
from tracker.scrapers.vandenborre import VandenBorreScraper
from tracker.net.offline import read_text_file
from support import FIXTURES


def run(cls, key, overrides=None, env=None):
    cfg = load_cfg()
    ctx, fetcher = fixture_ctx(cfg, overrides)
    if env is not None:
        ctx = ScrapeContext(ctx.http, ctx.specs, env)
    return cls(cfg.stores[key]).run(ctx), fetcher


class AppleTests(unittest.TestCase):
    def test_parity_prices_and_no_m5_lookup(self):
        rows, _ = run(AppleScraper, "apple")
        got = {r.config_id: r for r in rows}
        self.assertEqual(set(got), {AIR, PRO_M6})                       # el Pro M5 no se busca en Apple y no es un fallo
        self.assertEqual((got[AIR].price_eur, got[AIR].verified, got[AIR].condition), (1429.0, True, "nuevo"))
        self.assertEqual((got[PRO_M6].price_eur, got[PRO_M6].verified), (2329.0, True))
        self.assertIn("PRODUCT_SELECTION_BOOTSTRAP", got[AIR].evidence)

    def test_only_base_config_not_gpu10_nor_nano(self):
        body = read_text_file(FIXTURES / "real/apple_pro.html.gz")
        items = apple_items(body)
        cands = AppleScraper(load_cfg().stores["apple"]).candidates(items, load_cfg().catalog.get(PRO_M6))
        self.assertTrue(cands)
        self.assertTrue(all("nano" not in text.lower() for _, _, text, _ in cands))
        self.assertTrue(all("16 Go" in text and "puce M6" in text for _, _, text, _ in cands))
        self.assertEqual(latest_chip(items, "pro"), "m6")
        self.assertEqual(bootstrap_prices(body)["14inch-silver-standard-m6-12-12"], 2329.0)

    def test_price_mismatch_with_bootstrap_is_not_verified(self):
        rows, _ = run(AppleScraper, "apple")
        air_url = next(u for u, e in __import__("json").loads((FIXTURES / "manifest.json").read_text()).items() if "13-pouces-bleu-ciel" in u)
        bad = '<script type="application/ld+json">{"@type":"Product","name":"MacBook Air, 13 pouces, puce M5, CPU 10 cœurs, GPU 8 cœurs, Minuit, 16 Go de mémoire, 512 Go de stockage","offers":{"@type":"Offer","price":999,"priceCurrency":"EUR"}}</script>'
        rows, _ = run(AppleScraper, "apple", {air_url: {"body": bad, "code": 200}})
        air = next(r for r in rows if r.config_id == AIR)
        self.assertFalse(air.verified)
        self.assertIn("AUTOCHEQUEO FALLA", air.note)

    def test_blocked_site_gives_blocked_status(self):
        rows, _ = run(AppleScraper, "apple", {"https://www.apple.com/be-fr/shop/buy-mac/macbook-air": {"body": "Access Denied", "code": 403}})
        air = next(r for r in rows if r.config_id == AIR)
        self.assertEqual((air.query_status, air.price_eur, air.verified), ("blocked", None, False))


class CoolblueTests(unittest.TestCase):
    def test_parity(self):
        rows, _ = run(CoolblueScraper, "coolblue")
        got = {r.config_id: r for r in rows}
        self.assertEqual(got[AIR].price_eur, 1339.0)
        self.assertEqual(got[PRO_M6].price_eur, 1999.0)
        self.assertEqual(got[PRO_M5].price_eur, 2019.0)
        self.assertTrue(all(r.verified and r.availability == "InStock" and r.variant == "AZERTY" for r in rows))
        self.assertIn("precio anterior tachado 2329.0", got[PRO_M6].note)

    def test_visible_price_must_match_jsonld(self):
        rows, _ = run(CoolblueScraper, "coolblue", {"https://www.coolblue.be/fr/produit/971049/apple-macbook-pro-14-pouces-m5-2025-16-go-1-to-noir-azerty.html":
            {"body": '<script type="application/ld+json">{"@type":"Product","name":"Apple MacBook Pro 14 Pouces M5 2025 16 Go/1 To Noir AZERTY","offers":{"price":1111,"priceCurrency":"EUR"}}</script>1.999,-', "code": 200}})
        m5 = next(r for r in rows if r.config_id == PRO_M5)
        self.assertFalse(m5.verified)
        self.assertIn("AUTOCHEQUEO", m5.note)
        self.assertEqual(visible_prices("a 1.339<!-- -->,- b 999,-"), {1339, 999})


class MediaMarktTests(unittest.TestCase):
    def test_parity_cheapest_azerty_variant(self):
        rows, _ = run(MediaMarktScraper, "mediamarkt")
        got = {r.config_id: r for r in rows}
        self.assertEqual((got[AIR].price_eur, got[AIR].verified, got[AIR].availability), (1299.0, True, "InStock"))
        self.assertIn("Starlight", got[AIR].title)
        self.assertIn("1339", got[AIR].note)                              # otras variantes
        self.assertEqual((got[PRO_M6].price_eur, got[PRO_M6].verified), (1999.0, True))
        self.assertIn("Space Black", got[PRO_M6].title)
        self.assertFalse(got[PRO_M5].verified)                           # sin Pro M5 base en MediaMarkt: no encontrado
        self.assertEqual(got[PRO_M5].query_status, "not_found")

    def test_own_page_price_mismatch_unverified(self):
        starlight = "https://www.mediamarkt.be/fr/product/_apple-macbook-air-13-pouces-m5-16-gb-512-gb-starlight-azerty-2222811.html"
        rows, _ = run(MediaMarktScraper, "mediamarkt", {starlight: {"body": "<html></html>", "code": 200}})
        air = next(r for r in rows if r.config_id == AIR)
        self.assertFalse(air.verified)


class CashConvertersTests(unittest.TestCase):
    def test_parity_used_prices_in_stock_only(self):
        rows, fetcher = run(CashConvertersScraper, "cashconverters")
        self.assertTrue(all(r.condition == "segunda_mano" for r in rows))
        air = by_variant([r for r in rows if r.config_id == AIR and r.verified])
        self.assertEqual({v.split(" #")[0]: r.price_eur for v, r in air.items()}, {"Bruxelles": 1099.99, "Evere": 1099.99, "Antwerpen": 1299.99})
        pro = [r for r in rows if r.config_id == PRO_M5 and r.verified]
        self.assertEqual(sorted((r.variant.split(" #")[0], r.price_eur) for r in pro), [("Antwerpen", 1599.99), ("Etterbeek", 1499.99)])
        self.assertTrue(any("QWERTY" in r.note for r in pro if r.variant.startswith("Etterbeek")))
        self.assertFalse(any(r.verified for r in rows if r.config_id == PRO_M6))
        # el agotado (Jette 999,99) se lee en la ficha y NO se incluye
        self.assertFalse(any(r.price_eur == 999.99 for r in rows))
        self.assertTrue(any("1309116" in u for u in fetcher.requested))

    def test_never_uses_forbidden_internal_search(self):
        _, fetcher = run(CashConvertersScraper, "cashconverters")
        self.assertFalse(any("recherche" in u or "search" in u or "order=" in u for u in fetcher.requested))
        self.assertTrue(all(u.startswith("https://www.cashconverters.be/") for u in fetcher.requested))

    def test_sheet_contradicting_config_is_discarded(self):
        wrong = ('<script type="application/ld+json">{"@type":"Product","name":"macbook air M5 8 GB 256","description":"macbook air M5 8 GB 256",'
                 '"offers":{"@type":"Offer","price":"500.00","priceCurrency":"EUR","availability":"https://schema.org/InStock"}}</script>')
        url = "https://www.cashconverters.be/fr/ordinateurs-portables/1317955-pc-portable-apple-macbook-air-m5-16-gb-512.html"
        rows, _ = run(CashConvertersScraper, "cashconverters", {url: {"body": wrong, "code": 200}})
        self.assertFalse(any(r.price_eur == 500.0 for r in rows))
        self.assertFalse(any("Bruxelles" in r.variant for r in rows if r.verified))

    def test_category_unavailable_reports_failure_for_every_config(self):
        rows, _ = run(CashConvertersScraper, "cashconverters", {"https://www.cashconverters.be/fr/135-ordinateurs-portables": {"body": "Access Denied", "code": 403}})
        self.assertEqual({r.query_status for r in rows}, {"blocked"})
        self.assertEqual(len(rows), 3)


class PendingAndLinkTests(unittest.TestCase):
    def test_vandenborre_and_krefel_pending_and_nothing_requested(self):
        for cls, key, host in ((VandenBorreScraper, "vandenborre", "vandenborre.be"), (KrefelScraper, "krefel", "krefel.be")):
            rows, fetcher = run(cls, key)
            self.assertEqual({r.query_status for r in rows}, {"pending"}, key)
            self.assertTrue(all(r.price_eur is None and not r.verified for r in rows))
            self.assertEqual(fetcher.requested, ["https://www.%s/robots.txt" % host])    # solo se intenta robots.txt

    def test_link_only_makes_zero_requests(self):
        cfg = load_cfg()
        for key in ("amazon", "bol"):
            ctx, fetcher = fixture_ctx(cfg)
            rows = LinkOnlyScraper(cfg.stores[key]).run(ctx)
            self.assertTrue(rows)
            self.assertEqual(fetcher.requested, [])
            self.assertTrue(all(r.query_status == "link_only" and r.price_eur is None and r.url for r in rows))

    def test_official_feed_without_access_is_pending(self):
        rows, fetcher = run(OfficialFeedScraper, "fnac", env={})
        self.assertEqual({r.query_status for r in rows}, {"pending_official_source"})
        self.assertEqual(fetcher.requested, [])

    def test_official_feed_reads_csv_exact_matches_only(self):
        import tempfile, os
        csv_text = ("product_name;search_price;aw_deep_link;in_stock\n"
                    "Apple MacBook Air 13 pouces M5 16 Go 512 Go;1319,00;https://fnac.test/air;1\n"
                    "Apple MacBook Air 15 pouces M5 16 Go 512 Go;1499,00;https://fnac.test/air15;1\n"
                    "Apple MacBook Pro 14 pouces M5 Pro 24 Go 1 To;2949,00;https://fnac.test/pro;1\n")
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "feed.csv")
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(csv_text)
            rows, _ = run(OfficialFeedScraper, "fnac", env={"FNAC_FEED_PATH": path})
        got = {r.config_id: r for r in rows}
        self.assertEqual((got[AIR].price_eur, got[AIR].verified, got[AIR].url), (1319.0, True, "https://fnac.test/air"))
        self.assertEqual(got[PRO_M6].query_status, "not_found")
        self.assertEqual(got[PRO_M5].query_status, "not_found")


if __name__ == "__main__":
    unittest.main()
