"""Pipeline de extremo a extremo con fixtures: 8 etapas, aislamiento de tiendas, persistencia y comparación entre días."""
import datetime as dt
import os
import re
import tempfile
import unittest
from unittest import mock

from support import AIR, MANIFEST, PRO_M5, PRO_M6, fixture_ctx, load_cfg
from tracker.net.offline import ManifestFetcher
from tracker.pipeline import EXIT_NO_DATA, EXIT_OK, EXIT_MAIL_FAILED, PipelineOptions, run_pipeline
from tracker.scrapers.coolblue import CoolblueScraper
from tracker.storage import Storage

COOLBLUE_M5 = "https://www.coolblue.be/fr/produit/971049/apple-macbook-pro-14-pouces-m5-2025-16-go-1-to-noir-azerty.html"


def coolblue_m5_page(price: int) -> dict:
    """Ficha de Coolblue (JSON-LD + importe visible coherentes) con otro precio."""
    body = ('<script type="application/ld+json">{"@type":"Product","name":"Apple MacBook Pro 14 Pouces M5 2025 16 Go/1 To Noir AZERTY",'
            '"offers":{"@type":"Offer","priceCurrency":"EUR","price":%d,"availability":"https://schema.org/InStock"}}</script>%s,-' % (price, "{:,}".format(price).replace(",", ".")))
    return {"body": body, "code": 200}


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg = load_cfg()
        self.db = os.path.join(self.tmp.name, "data", "prices.db")

    def run_day(self, day, overrides=None, env=None, **opts):
        fetcher = ManifestFetcher(MANIFEST)
        fetcher.entries = {**fetcher.entries, **(overrides or {})}
        defaults = dict(db_path=self.db, send_mail=False, out_dir=os.path.join(self.tmp.name, "out"), fetcher=fetcher, sleeper=lambda s: None,
                        clock=lambda: dt.datetime.fromisoformat(day + "T06:00:00+00:00"))
        defaults.update(opts)
        return run_pipeline(self.cfg, PipelineOptions(**defaults), env if env is not None else {})

    def test_full_run_stores_and_reports_with_parity_values(self):
        result = self.run_day("2026-12-30")
        self.assertEqual(result.exit_code, EXIT_OK)
        prices = {(o.store, o.config_id, o.condition, o.variant.split(" #")[0]): o.price_eur for o in result.observations if o.has_verified_price}
        expected = {("Apple Store", AIR, "nuevo", ""): 1429.0, ("Apple Store", PRO_M6, "nuevo", ""): 2329.0,
                    ("Coolblue", AIR, "nuevo", "AZERTY"): 1339.0, ("Coolblue", PRO_M6, "nuevo", "AZERTY"): 1999.0,
                    ("MediaMarkt", AIR, "nuevo", "AZERTY"): 1299.0, ("MediaMarkt", PRO_M6, "nuevo", "AZERTY"): 1999.0,
                    ("Cash Converters", AIR, "segunda_mano", "Bruxelles"): 1099.99, ("Cash Converters", AIR, "segunda_mano", "Evere"): 1099.99,
                    ("Cash Converters", AIR, "segunda_mano", "Antwerpen"): 1299.99, ("Cash Converters", PRO_M5, "segunda_mano", "Etterbeek"): 1499.99,
                    ("Cash Converters", PRO_M5, "segunda_mano", "Antwerpen"): 1599.99, ("Coolblue", PRO_M5, "nuevo", "AZERTY"): 2019.0}
        for key, price in expected.items():
            self.assertEqual(prices.get(key), price, key)
        self.assertTrue(os.path.exists(self.db))
        self.assertEqual(sorted(os.listdir(os.path.join(self.tmp.name, "out"))), ["informe-2026-12-30.html", "informe-2026-12-30.md"])
        self.assertIn("Apple Store", result.report.markdown)

    def test_one_store_raising_does_not_stop_the_others(self):
        with mock.patch.object(CoolblueScraper, "run", side_effect=RuntimeError("boom")):
            result = self.run_day("2026-12-30")
        coolblue = [o for o in result.observations if o.store == "Coolblue"]
        self.assertTrue(coolblue and all(o.query_status == "error" and "boom" in o.note for o in coolblue))
        self.assertTrue(any(o.store == "Apple Store" and o.verified for o in result.observations))
        self.assertTrue(any(o.store == "Cash Converters" and o.verified for o in result.observations))
        self.assertEqual(result.exit_code, EXIT_OK)
        self.assertIn("error de red o de la web", result.report.markdown.split("## F)")[1])
        self.assertTrue(any(s.store == "Coolblue" and "boom" in s.error for s in result.summaries))

    def test_blocked_store_cut_and_others_continue(self):
        result = self.run_day("2026-12-30", {"https://www.mediamarkt.be/fr/product/_apple-macbook-air-13-pouces-m5-16-gb-512-gb-midnight-azerty-2222821.html": {"body": "Access Denied", "code": 403}})
        mm = [o for o in result.observations if o.store == "MediaMarkt"]
        self.assertTrue(all(not o.verified and o.price_eur is None for o in mm))
        self.assertIn("blocked", {o.query_status for o in mm})
        self.assertTrue(any(o.store == "Coolblue" and o.verified for o in result.observations))

    def test_two_days_compare_against_history(self):
        self.run_day("2026-12-29")
        second = self.run_day("2026-12-30", {COOLBLUE_M5: coolblue_m5_page(1949)})
        analysis = second.analysis
        m5 = next(s for g in analysis.groups for s in g.series if s.obs.store == "Coolblue" and g.config_id == PRO_M5)
        self.assertEqual((m5.label, m5.previous_price, m5.delta_eur, m5.previous_date), ("bajo", 2019.0, -70.0, "2026-12-29"))
        same = next(s for g in analysis.groups for s in g.series if s.obs.store == "Coolblue" and g.config_id == AIR)
        self.assertEqual(same.label, "sin_cambios")
        self.assertIn("−70 € (−3,5 %) vs 29/12/2026", second.report.markdown)
        self.assertIn("ahorras 70 €", second.report.markdown)
        self.assertEqual(second.analysis.previous_run_date, "2026-12-29")
        self.assertEqual(sum(1 for g in analysis.groups for s in g.series if s.label == "desaparecido"), 0)

    def test_second_day_with_missing_listing_marks_article_gone_and_chart_has_points(self):
        self.run_day("2026-12-29")
        # el día 2 la categoría ya no incluye el artículo de Evere (se vendió): se elimina de las páginas 2 y 3
        overrides = {}
        for page in (2, 3):
            url = "https://www.cashconverters.be/fr/135-ordinateurs-portables?page=%d" % page
            body = ManifestFetcher(MANIFEST)(url)[1]
            overrides[url] = {"body": re.sub(r'<article class="product-miniature[^>]*data-id-product="1321819".*?</article>', "", body, flags=re.S), "code": 200}
        second = self.run_day("2026-12-30", overrides)
        gone = [s for g in second.analysis.groups for s in g.series if s.label == "desaparecido"]
        self.assertEqual([s.obs.variant.split(" #")[0] for s in gone], ["Evere"])
        self.assertIn("Desaparecidos (1)", second.report.markdown)
        air_new = next(g for g in second.analysis.groups if g.config_id == AIR and g.condition == "nuevo")
        self.assertEqual([p for _, p in air_new.chart], [1299.0, 1299.0])
        self.assertIn("<polyline", second.report.html)

    def test_immutable_history_and_previous_price_persisted(self):
        self.run_day("2026-12-29")
        self.run_day("2026-12-30")
        storage = Storage(self.db)
        rows = storage.fetch_observations(config_id=AIR)
        self.assertGreater(len(rows), 10)
        self.assertEqual(len(storage.run_ids()), 2)
        today = [o for o in rows if o.run_id.endswith("20261230T060000Z") and o.store == "Coolblue"][0]
        self.assertEqual(today.previous_price_eur, 1339.0)
        self.assertGreater(storage.conn.execute("SELECT COUNT(*) FROM request_log").fetchone()[0], 20)
        with self.assertRaises(Exception):
            storage.conn.execute("DELETE FROM observations")
        storage.close()

    def test_dry_run_writes_nothing(self):
        result = self.run_day("2026-12-30", dry_run=True)
        self.assertFalse(os.path.exists(self.db))
        self.assertFalse(os.path.exists(os.path.join(self.tmp.name, "out")))
        self.assertTrue(result.report.markdown)

    def test_only_filter_runs_selected_stores(self):
        result = self.run_day("2026-12-30", only=["apple"], dry_run=True)
        self.assertEqual({o.store for o in result.observations}, {"Apple Store"})
        self.assertEqual({o.config_id for o in result.observations}, {AIR, PRO_M6})

    def test_unverified_config_not_queried_by_default(self):
        cfg_text = (MANIFEST.parent.parent.parent / "config" / "products.toml").read_text(encoding="utf-8")
        self.assertEqual(len(re.findall(r"^status = \"verified\"", cfg_text, re.M)), 3)
        from tracker.models import ProductSpec
        from tracker.products import Catalog
        extra = ProductSpec("air", 13, "m5", 24, 1024, status="unverified")
        self.cfg.catalog = Catalog([*self.cfg.catalog, extra])
        result = self.run_day("2026-12-30", dry_run=True)
        self.assertNotIn(extra.config_id, {o.config_id for o in result.observations})

    def test_no_data_exit_code_when_everything_fails(self):
        fetcher = ManifestFetcher({}, MANIFEST.parent)
        result = run_pipeline(self.cfg, PipelineOptions(db_path=self.db, send_mail=False, out_dir=self.tmp.name, fetcher=fetcher, sleeper=lambda s: None), {})
        self.assertEqual(result.exit_code, EXIT_NO_DATA)

    def test_mail_failure_exit_code_and_report_saved(self):
        result = self.run_day("2026-12-30", send_mail=True)
        self.assertEqual(result.exit_code, EXIT_MAIL_FAILED)
        self.assertTrue(all(os.path.exists(p) for p in result.delivery.saved_paths))

    def test_mail_sent_with_env_credentials(self):
        smtp = mock.MagicMock()
        env = {"SMTP_HOST": "h", "MAIL_TO": "me@example.test", "SMTP_USER": "u", "SMTP_PASSWORD": "p"}
        result = self.run_day("2026-12-30", env=env, send_mail=True, smtp_factory=mock.MagicMock(return_value=smtp))
        self.assertEqual(result.exit_code, EXIT_OK)
        smtp.send_message.assert_called_once()

    def test_robots_gate_applies_to_every_request(self):
        result = self.run_day("2026-12-30", dry_run=True)
        for rec in result.requests:
            if rec.http and not rec.url.endswith("robots.txt"):
                host = rec.url.split("/")[2]
                self.assertTrue(any(r.url == "https://%s/robots.txt" % host and r.ts <= rec.ts for r in result.requests), rec.url)
        self.assertFalse(any("krefel.be/fr" in r.url and r.http for r in result.requests))           # robots ilegible: nada pedido
        self.assertFalse(any("amazon" in r.url or "bol.com" in r.url or "fnac" in r.url for r in result.requests))


if __name__ == "__main__":
    unittest.main()
