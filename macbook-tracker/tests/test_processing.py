"""Validación: precios anormales, errores de extracción y configuraciones que no coinciden (casos límite)."""
import unittest

from support import AIR, PRO_M5, PRO_M6, load_cfg, obs
from tracker.processing import history_medians, process_observations


def process(rows, medians=None):
    return process_observations(rows, load_cfg().catalog, medians)


class ProcessingTests(unittest.TestCase):
    def test_valid_observation_passes_unchanged(self):
        result = process([obs(price=1339.0, title="Apple MacBook Air 13 Pouces M5 16 Go/512 Go Minuit AZERTY")])
        self.assertEqual(len(result.accepted), 1)
        self.assertTrue(result.accepted[0].has_verified_price)

    def test_extraction_errors_become_no_reading(self):
        cases = {"cero": dict(price=0.0), "negativo": dict(price=-5.0), "NaN": dict(price=float("nan")), "fuera de rango bajo": dict(price=99.0),
                 "fuera de rango alto": dict(price=99999.0), "rango del catálogo (Air nuevo > 2200)": dict(price=2900.0),
                 "moneda": dict(price=1339.0, currency="USD")}
        for name, kw in cases.items():
            result = process([obs(**kw)])
            row = result.accepted[0]
            self.assertIsNone(row.price_eur, name)
            self.assertFalse(row.verified, name)
            self.assertEqual(row.query_status, "error", name)
            self.assertIn("ERROR DE EXTRACCIÓN", row.note, name)

    def test_range_string_is_not_a_price(self):
        from tracker.parsing import parse_number
        self.assertIsNone(parse_number("1299-1429"))

    def test_used_has_its_own_plausible_range(self):
        self.assertIsNotNone(process([obs("Cash Converters", AIR, 650.0, condition="segunda_mano", variant="X #1")]).accepted[0].price_eur)
        self.assertIsNone(process([obs(price=650.0)]).accepted[0].price_eur)       # 650 € como NUEVO no es plausible

    def test_verified_without_price_or_price_without_verification(self):
        no_price = process([obs(price=None, verified=True, status="ok")]).accepted[0]
        self.assertFalse(no_price.verified)
        self.assertEqual(no_price.query_status, "not_found")
        unverified = process([obs(price=1339.0, verified=False, status="not_found")]).accepted[0]
        self.assertIsNone(unverified.price_eur)
        self.assertIn("no verificado", unverified.note)

    def test_link_only_never_carries_price(self):
        row = process([obs("Amazon", AIR, 1.0, status="link_only", verified=True)]).accepted[0]
        self.assertIsNone(row.price_eur)
        self.assertFalse(row.verified)

    def test_unknown_config_and_condition_rejected_with_reason(self):
        result = process([obs(config_id="mba-13-m9-16-512"), obs(condition="reacondicionado")])
        self.assertEqual(len(result.accepted), 0)
        self.assertEqual(len(result.rejected), 2)
        self.assertIn("desconocida", result.rejected[0].reason)

    def test_title_contradicting_config_is_discarded(self):
        for title in ("Apple MacBook Pro 14 Pouces M5 Pro 24 Go/1 To", "Apple MacBook Air 15 Pouces M5 16 Go/512 Go", "Apple MacBook Air 13 M5 16 Go/256 Go",
                      "Apple MacBook Air 13 M4 16 Go/512 Go"):
            result = process([obs(price=1339.0, title=title)])
            self.assertEqual(result.accepted, [], title)
            self.assertIn("no coincide", result.rejected[0].reason)

    def test_new_offer_with_used_title_discarded(self):
        result = process([obs(price=1339.0, title="Apple MacBook Air 13 M5 16 Go 512 Go reconditionné")])
        self.assertEqual(len(result.rejected), 1)

    def used(self, price, **kw):
        return obs("Cash Converters", PRO_M5, price, condition="segunda_mano", variant="Evere #1", **kw)

    def test_suspicious_price_vs_history(self):
        medians = history_medians([(PRO_M5, "segunda_mano", 1500.0)] * 5)
        low, high = (process([self.used(p)], medians).accepted[0] for p in (850.0, 2600.0))
        for row in (low, high):
            self.assertTrue(row.suspicious)
            self.assertFalse(row.verified)
            self.assertFalse(row.has_verified_price)
            self.assertIn("PRECIO ANORMAL", row.note)
        normal = process([self.used(1400.0)], medians).accepted[0]                     # -6,7 %: legítimo
        self.assertFalse(normal.suspicious)
        self.assertTrue(normal.has_verified_price)

    def test_deviation_boundaries(self):
        medians = history_medians([(PRO_M5, "segunda_mano", 1500.0)] * 3)
        flags = {price: process([self.used(price)], medians).accepted[0].suspicious for price in (975.0, 974.99, 2250.0, 2250.01)}
        self.assertEqual(flags, {975.0: False, 974.99: True, 2250.0: False, 2250.01: True})     # -35 % y +50 % exactos son válidos

    def test_not_enough_history_does_not_flag(self):
        medians = history_medians([(AIR, "nuevo", 1339.0)] * 2)
        self.assertFalse(process([obs(price=1000.0)], medians).accepted[0].suspicious)

    def test_new_and_used_history_are_separate(self):
        medians = history_medians([(AIR, "segunda_mano", 1100.0)] * 5)
        row = process([obs(price=1339.0)], medians).accepted[0]                        # el histórico USADO no juzga un precio NUEVO
        self.assertFalse(row.suspicious)

    def test_duplicates_keep_best_and_store_names_are_canonical(self):
        rows = [obs("Coolblue.be", price=None), obs("Coolblue.be", price=1339.0)]
        result = process_observations(rows, load_cfg().catalog, None, lambda n: "Coolblue")
        self.assertEqual(len(result.accepted), 1)
        self.assertEqual((result.accepted[0].store, result.accepted[0].price_eur), ("Coolblue", 1339.0))
        self.assertEqual(len(result.rejected), 1)


if __name__ == "__main__":
    unittest.main()
