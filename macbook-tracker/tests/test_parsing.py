"""Utilidades de lectura: números, rangos, JSON-LD, disponibilidad y variantes."""
import unittest

from tracker.parsing import (availability_code, json_ld_objects, keyboard_layout, offer_records, parse_number, variant_from_title)


class ParsingTests(unittest.TestCase):
    def test_numbers(self):
        self.assertEqual(parse_number("1 299,99 €"), 1299.99)
        self.assertEqual(parse_number("1.299,99"), 1299.99)
        self.assertEqual(parse_number("1,299.99"), 1299.99)
        self.assertEqual(parse_number("1299.99"), 1299.99)
        self.assertEqual(parse_number(1339), 1339.0)
        self.assertEqual(parse_number("1\xa0099,99"), 1099.99)

    def test_ranges_and_garbage_are_not_prices(self):
        for bad in ("1299-1429", "1299 – 1429", "1299 a 1429", "", None, "n/a", True):
            self.assertIsNone(parse_number(bad), bad)

    def test_json_ld_flattens_graph_and_ignores_broken_blocks(self):
        page = ('<script type="application/ld+json">{"@graph":[{"@type":"Product","name":"A"},{"@type":"Offer"}]}</script>'
                '<script type="application/ld+json">{roto</script><script type="application/ld+json">[{"@type":"Product","name":"B"}]</script>')
        self.assertEqual([o["name"] for o in json_ld_objects(page) if o["@type"] == "Product"], ["A", "B"])

    def test_availability(self):
        self.assertEqual(availability_code("https://schema.org/InStock"), "InStock")
        self.assertEqual(availability_code("https://schema.org/SoldOut"), "OutOfStock")
        self.assertEqual(availability_code("https://schema.org/PreOrder"), "BackOrder")
        self.assertEqual(availability_code(None), "unknown")

    def test_variant_and_layout(self):
        self.assertEqual(variant_from_title("APPLE MacBook Air - 16 GB - 512 GB - Midnight - AZERTY"), "Midnight - AZERTY")
        self.assertEqual(keyboard_layout("MacBook (QWERTY) Pro"), "QWERTY")
        self.assertEqual(keyboard_layout("sin teclado"), "")

    def test_offer_records_variants_and_itemlist(self):
        ld = [{"@type": "BuyAction", "object": {"@type": "ProductGroup", "name": "G", "url": "/g", "offers": {"price": 10, "url": "/g"},
                                                "hasVariant": [{"name": "V1", "offers": {"price": 9, "url": "/v1", "availability": "https://schema.org/InStock"}}]}},
              {"@type": "ItemList", "itemListElement": [{"item": {"name": "I1", "url": "/i1", "offers": {"price": 8}}}]}]
        records = {r.name: r for r in offer_records(ld, "https://s.test")}
        self.assertEqual(records["V1"].url, "https://s.test/v1")
        self.assertEqual(records["I1"].price, 8.0)
        self.assertEqual(records["G"].price, 10.0)


if __name__ == "__main__":
    unittest.main()
