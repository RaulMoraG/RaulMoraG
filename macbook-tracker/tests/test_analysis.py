"""Análisis con series sintéticas: mín/máx/media, variación diaria, 7/30 días, clasificación, oportunidades y gráfico."""
import unittest

from support import AIR, PRO_M5, obs
from tracker.analysis import (LABEL_DOWN, LABEL_GONE, LABEL_NEW, LABEL_NO_READING, LABEL_NO_STOCK, LABEL_SAME, LABEL_SUSPICIOUS,
                              LABEL_UP, analyse, daily_best, make_stats, window)

MODES = {"Coolblue": "scraper", "MediaMarkt": "scraper", "Cash Converters": "scraper", "Amazon": "link_only", "Fnac": "official_feed"}


def history(prices_by_day: dict, store="Coolblue", **kw):
    return [obs(store, price=p, day=d, **kw) for d, p in prices_by_day.items()]


def series_of(analysis, store, condition="nuevo", config=AIR):
    group = next(g for g in analysis.groups if g.config_id == config and g.condition == condition)
    return next(s for s in group.series if s.obs.store == store)


class AnalysisTests(unittest.TestCase):
    def test_down_up_same_new(self):
        rows = (history({"2026-12-29": 1400.0, "2026-12-30": 1339.0}) + history({"2026-12-29": 1300.0, "2026-12-30": 1350.0}, "MediaMarkt")
                + history({"2026-12-29": 1500.0, "2026-12-30": 1500.0}, "Apple Store") + [obs("Krefel", price=1299.0, day="2026-12-30")])
        analysis = analyse(rows, "run-2026-12-30", {**MODES, "Apple Store": "scraper", "Krefel": "scraper"}, [AIR])
        down = series_of(analysis, "Coolblue")
        self.assertEqual((down.label, down.delta_eur, down.delta_pct, down.previous_price, down.previous_date), (LABEL_DOWN, -61.0, -4.36, 1400.0, "2026-12-29"))
        up = series_of(analysis, "MediaMarkt")
        self.assertEqual((up.label, up.delta_eur), (LABEL_UP, 50.0))
        self.assertEqual(series_of(analysis, "Apple Store").label, LABEL_SAME)
        new = series_of(analysis, "Krefel")
        self.assertEqual((new.label, new.previous_price), (LABEL_NEW, None))
        self.assertEqual(analysis.previous_run_date, "2026-12-29")

    def test_previous_is_last_verified_reading_not_necessarily_yesterday(self):
        rows = history({"2026-12-25": 1400.0, "2026-12-28": None, "2026-12-30": 1350.0})
        series = series_of(analyse(rows, "run-2026-12-30", MODES, [AIR]), "Coolblue")
        self.assertEqual((series.previous_price, series.previous_date, series.label), (1400.0, "2026-12-25", LABEL_DOWN))

    def test_old_data_is_never_treated_as_current(self):
        rows = history({"2026-12-29": 1400.0}) + [obs("Coolblue", price=None, status="blocked", day="2026-12-30")]
        analysis = analyse(rows, "run-2026-12-30", MODES, [AIR])
        series = series_of(analysis, "Coolblue")
        self.assertEqual(series.label, LABEL_NO_READING)
        self.assertIsNone(series.price)
        self.assertIsNone(analysis.groups[0].best)                      # sin precio actual: no hay «mejor precio» con el dato de ayer

    def test_gone_and_out_of_stock(self):
        rows = [obs("Cash Converters", AIR, 1099.99, condition="segunda_mano", variant="Evere #1", day="2026-12-29"),
                obs("Cash Converters", AIR, 1299.99, condition="segunda_mano", variant="Antwerpen #2", day="2026-12-29"),
                obs("Cash Converters", AIR, 1299.99, condition="segunda_mano", variant="Antwerpen #2", day="2026-12-30"),
                obs("Coolblue", AIR, 1339.0, day="2026-12-29"), obs("Coolblue", AIR, 1339.0, day="2026-12-30", availability="OutOfStock")]
        analysis = analyse(rows, "run-2026-12-30", MODES, [AIR])
        used = next(g for g in analysis.groups if g.condition == "segunda_mano")
        gone = [s for s in used.series if s.label == LABEL_GONE]
        self.assertEqual([s.obs.variant for s in gone], ["Evere #1"])
        self.assertEqual(series_of(analysis, "Coolblue").label, LABEL_NO_STOCK)
        self.assertIsNone(next(g for g in analysis.groups if g.condition == "nuevo").best)   # agotado no es mejor precio

    def test_new_and_used_never_mixed(self):
        rows = [obs("Coolblue", AIR, 1339.0), obs("Cash Converters", AIR, 1099.99, condition="segunda_mano", variant="Evere #1")]
        analysis = analyse(rows, "run-2026-12-30", MODES, [AIR])
        best = {g.condition: g.best.price for g in analysis.groups}
        self.assertEqual(best, {"nuevo": 1339.0, "segunda_mano": 1099.99})
        self.assertEqual(len(analysis.groups_for("nuevo")[0].series), 1)

    def test_suspicious_not_used_as_best_or_opportunity(self):
        rows = history({"2026-12-29": 1400.0, "2026-12-30": 1339.0}) + [obs("MediaMarkt", price=700.0, day="2026-12-30", verified=False, suspicious=True)]
        analysis = analyse(rows, "run-2026-12-30", MODES, [AIR])
        group = analysis.groups[0]
        self.assertEqual(group.best.obs.store, "Coolblue")
        self.assertEqual(series_of(analysis, "MediaMarkt").label, LABEL_SUSPICIOUS)
        self.assertTrue(all(o.series.obs.store != "MediaMarkt" for o in group.opportunities))
        self.assertEqual(analysis.counts[LABEL_SUSPICIOUS], 1)

    def test_stats_and_windows(self):
        days = {"2026-11-20": 1500.0, "2026-12-01": 1450.0, "2026-12-24": 1400.0, "2026-12-27": 1380.0, "2026-12-30": 1340.0}
        series = series_of(analyse(history(days), "run-2026-12-30", MODES, [AIR]), "Coolblue")
        self.assertEqual((series.stats_all.minimum, series.stats_all.maximum, series.stats_all.mean, series.stats_all.n), (1340.0, 1500.0, 1414.0, 5))
        self.assertEqual((series.w7.stats.n, series.w7.first, series.w7.last, series.w7.change_eur), (3, 1400.0, 1340.0, -60.0))
        self.assertEqual(series.w7.change_pct, -4.29)
        self.assertEqual(series.w30.stats.n, 4)                          # 20/11 queda fuera de 30 días
        self.assertEqual(series.w30.stats.maximum, 1450.0)

    def test_opportunities_ranked_with_savings(self):
        rows = (history({"2026-12-20": 1500.0, "2026-12-25": 1500.0, "2026-12-29": 1500.0, "2026-12-30": 1300.0}, "Coolblue")
                + history({"2026-12-20": 1400.0, "2026-12-25": 1400.0, "2026-12-29": 1400.0, "2026-12-30": 1380.0}, "MediaMarkt"))
        group = analyse(rows, "run-2026-12-30", MODES, [AIR]).groups[0]
        first, second = group.opportunities
        self.assertEqual(first.series.obs.store, "Coolblue")
        self.assertEqual((first.saving_vs_previous, first.saving_vs_previous_pct), (200.0, 13.33))
        self.assertEqual(first.saving_vs_avg30, 150.0)       # media 30 d (1450) incluye hoy
        self.assertEqual(second.series.obs.store, "MediaMarkt")
        self.assertEqual(second.saving_vs_previous, 20.0)

    def test_no_opportunity_without_history(self):
        group = analyse([obs()], "run-2026-12-30", MODES, [AIR]).groups[0]
        self.assertEqual(group.opportunities, [])

    def test_best_price_variation_vs_previous_run(self):
        rows = history({"2026-12-29": 1400.0, "2026-12-30": 1339.0}) + history({"2026-12-29": 1450.0, "2026-12-30": 1450.0}, "MediaMarkt")
        group = analyse(rows, "run-2026-12-30", MODES, [AIR]).groups[0]
        self.assertEqual((group.best_delta_eur, group.best_delta_pct, group.previous_best_price, group.previous_best_date), (-61.0, -4.36, 1400.0, "2026-12-29"))

    def test_daily_best_chart_series(self):
        rows = (history({"2026-12-10": 1400.0, "2026-12-20": 1380.0, "2026-12-30": 1339.0}) + history({"2026-12-20": 1350.0, "2026-12-30": 1500.0}, "MediaMarkt")
                + history({"2026-10-01": 1000.0}) + [obs("Cash Converters", AIR, 1100.0, condition="segunda_mano", variant="E #1", day="2026-12-30")])
        chart = daily_best(rows, AIR, "nuevo", "2026-12-30")
        self.assertEqual(chart, [("2026-12-10", 1400.0), ("2026-12-20", 1350.0), ("2026-12-30", 1339.0)])   # fuera de 30 días y usado excluidos
        self.assertEqual(daily_best(rows, AIR, "segunda_mano", "2026-12-30"), [("2026-12-30", 1100.0)])

    def test_store_statuses_and_counts(self):
        rows = [obs("Coolblue", price=1339.0), obs("MediaMarkt", price=None, status="blocked"), obs("Amazon", price=None, status="link_only", verified=False),
                obs("Fnac", price=None, status="pending_official_source", verified=False), obs("Cash Converters", price=None, status="maintenance")]
        stores = {s.store: s for s in analyse(rows, "run-2026-12-30", MODES, [AIR]).stores}
        self.assertTrue(stores["Coolblue"].responded)
        self.assertFalse(stores["MediaMarkt"].responded)
        self.assertIn("anti-bot", stores["MediaMarkt"].reason)
        self.assertIn("mantenimiento", stores["Cash Converters"].reason)
        self.assertEqual(stores["Amazon"].mode, "link_only")
        self.assertEqual(stores["Fnac"].mode, "pending_official_source")

    def test_make_stats_empty_and_window_empty(self):
        self.assertIsNone(make_stats([]))
        self.assertIsNone(window([], 7, "2026-12-30").stats)
        self.assertIsNone(window([], 7, "2026-12-30").change_pct)

    def test_unknown_run_raises(self):
        with self.assertRaises(ValueError):
            analyse([obs()], "run-inexistente", MODES, [AIR])


if __name__ == "__main__":
    unittest.main()
