"""Identificador estable, emparejado que NUNCA mezcla configuraciones y verificación del catálogo contra fuentes reales."""
import re
import unittest

from support import AIR, FIXTURES, PRO_M5, PRO_M6, load_cfg
from tracker.models import CONDITION_NEW, CONDITION_USED, ProductSpec, config_id_for
from tracker.net.offline import read_text_file
from tracker.parsing import json_ld_objects, offer_records
from tracker.products import Catalog, catalog_from_dict, matches_spec, parse_title
from tracker.scrapers.apple import apple_items
from tracker.scrapers.cashconverters import parse_cards


class ProductIdTests(unittest.TestCase):
    def test_config_ids_are_stable_and_distinct(self):
        self.assertEqual(config_id_for("air", 13, "m5", 16, 512), "mba-13-m5-16-512")
        self.assertEqual(config_id_for("pro", 14, "m6", 16, 1024), "mbp-14-m6-16-1024")
        self.assertEqual(config_id_for("pro", 14, "m5", 16, 1024), "mbp-14-m5-16-1024")
        self.assertEqual({s.config_id for s in load_cfg().catalog}, {AIR, PRO_M6, PRO_M5})

    def test_three_products_present_with_separate_ids(self):
        ids = load_cfg().catalog.ids()
        self.assertEqual(len(set(ids)), 3)

    def test_duplicate_catalog_entry_rejected(self):
        row = dict(family="air", screen_in=13, chip="m5", ram_gb=16, storage_gb=512, status="verified")
        with self.assertRaises(ValueError):
            catalog_from_dict({"products": [row, row]})

    def test_wrong_explicit_config_id_rejected(self):
        with self.assertRaises(ValueError):
            catalog_from_dict({"products": [dict(family="air", screen_in=13, chip="m5", ram_gb=16, storage_gb=512, config_id="mba-13-m5-16-256")]})


class MatchingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cat = load_cfg().catalog
        cls.air, cls.m6, cls.m5 = cls.cat.get(AIR), cls.cat.get(PRO_M6), cls.cat.get(PRO_M5)

    def test_real_titles_match_exactly_one_config(self):
        cases = [
            ("MacBook Air, 13 pouces, puce M5, CPU 10 cœurs, GPU 8 cœurs, Bleu ciel, 16 Go de mémoire, 512 Go de stockage", AIR),
            ("Apple MacBook Air 13 Pouces M5 (CPU 10 Cœurs/GPU 8 Cœurs) 16 Go/512 Go Minuit AZERTY", AIR),
            ("APPLE MacBook Air (2026) - 13 pouces - M5 (10C CPU/8C GPU) - 16 GB - 512 GB - Starlight - AZERTY", AIR),
            ("Apple MacBook Pro 14 inches M6 16GB / 1TB Black AZERTY", PRO_M6),
            ("APPLE MacBook Pro (2026) - 14 pouces - M6 (12C CPU/12C GPU) - 16 GB - 1TB - AZERTY - Space Black", PRO_M6),
            ("apple-macbook-pro-14-pouces-m5-2025-16-go-1-to-noir-azerty", PRO_M5),
            ('MacBook Pro M5 14" 16GB/1TB (seg. mano)', PRO_M5),
        ]
        for text, expected in cases:
            condition = CONDITION_USED if "seg. mano" in text else CONDITION_NEW
            found = [s.config_id for s in self.cat if matches_spec(text, s, condition, ())]
            self.assertEqual(found, [expected], text)

    def test_never_mixes_chip_variants(self):
        for text in ("MacBook Pro, 14 pouces, puce M5 Pro, CPU 15 cœurs, GPU 16 cœurs, Argent, 24 Go de mémoire, 1 To de stockage",
                     "MacBook Pro 14 M5 Max 16 GB 1 TB", "MacBook Pro 14 M5 Pro 16 GB 1 TB", "MacBook Pro 14 inches M7 16GB 1TB"):
            self.assertFalse(any(matches_spec(text, s, CONDITION_NEW, ()) for s in self.cat), text)
        self.assertFalse(matches_spec("MacBook Pro 14 M5 16GB 1TB", self.m6, CONDITION_NEW, ()))
        self.assertFalse(matches_spec("MacBook Pro 14 M6 16GB 1TB", self.m5, CONDITION_NEW, ()))

    def test_never_mixes_generation_in_slug(self):
        self.assertFalse(matches_spec("apple-macbook-air-13-pouces-2026-m3-cpu-10-coeurs-gpu-8-coeurs-16-go-512-go-lumiere-stellaire-azerty", self.air, CONDITION_NEW, ()))

    def test_never_mixes_screen_ram_disk(self):
        self.assertFalse(matches_spec("MacBook Air 15 pouces M5 16 Go 512 Go", self.air, CONDITION_NEW, ()))
        self.assertFalse(matches_spec("MacBook Pro 16 pouces M5 16 Go 1 To", self.m5, CONDITION_NEW, ()))
        self.assertFalse(matches_spec("MacBook Air 13 pouces M5 24 Go 512 Go", self.air, CONDITION_NEW, ()))
        self.assertFalse(matches_spec("MacBook Air 13 pouces M5 32 Go 1 To", self.air, CONDITION_NEW, ()))
        self.assertFalse(matches_spec("MacBook Air 13 pouces M5 16 Go 1 To", self.air, CONDITION_NEW, ()))
        self.assertFalse(matches_spec("MacBook Pro 14 pouces M6 16 Go 512 Go", self.m6, CONDITION_NEW, ()))
        self.assertFalse(matches_spec("MacBook Pro 14 pouces M6 24 Go 1 To", self.m6, CONDITION_NEW, ()))

    def test_nano_texture_is_a_separate_variant(self):
        text = "MacBook Pro, 14 pouces, puce M6, CPU 12 cœurs, GPU 12 cœurs, Noir sidéral, Verre d’écran nano‑texturé, 16 Go de mémoire, 1 To de stockage"
        self.assertFalse(matches_spec(text, self.m6, CONDITION_NEW, ()))
        self.assertFalse(matches_spec("MacBook Pro M6 14 16GB 1TB nanotexture", self.m6, CONDITION_NEW, ()))

    def test_qwerty_rejected_by_default(self):
        self.assertFalse(matches_spec("Apple MacBook Pro 14 inches M6 16GB / 1TB Black QWERTY", self.m6))
        self.assertTrue(matches_spec("Apple MacBook Pro 14 inches M6 16GB / 1TB Black QWERTY", self.m6, CONDITION_NEW, ()))

    def test_used_never_matches_new_and_accessories_excluded(self):
        self.assertFalse(matches_spec("MacBook Air 13 M5 16GB 512GB reconditionné", self.air, CONDITION_NEW))
        self.assertTrue(matches_spec("MacBook Air 13 M5 16GB 512GB reconditionné", self.air, CONDITION_USED))
        for bad in ("Batterie MacBook Air M5 13 16GB 512GB", "MacBook Air Intel i5 13 16GB 512GB", "Coque MacBook Air 13 M5"):
            self.assertFalse(matches_spec(bad, self.air, CONDITION_USED, ()), bad)

    def test_edge_cases_in_parsing(self):
        self.assertEqual(parse_title("macbook pro m5 16 1tb").ram_gb, 16)       # el 16 es RAM, no pantalla
        self.assertIsNone(parse_title("macbook pro m5 16 1tb").screen_in)
        self.assertEqual(parse_title("laptop macbook pro m5 16gb 1tera").storage_gb, 1024)
        self.assertEqual(parse_title('MacBook Air M5 13" 16GB/512GB').screen_in, 13)
        self.assertEqual(parse_title("macbook air a3449 m5 16 GB 512 mdp admin").storage_gb, 512)
        self.assertEqual(parse_title("macbook pro 14 m5 pro").chip, "m5pro")
        self.assertIsNone(parse_title("macbook sans puce").chip)

    def test_partial_match_only_when_no_contradiction(self):
        text = "PC Portable Apple (QWERTY) Macbook Pro 14 M5 10C GPU 10C 1"
        self.assertTrue(matches_spec(text, self.m5, CONDITION_USED, (), allow_partial=True))
        self.assertFalse(matches_spec(text, self.m5, CONDITION_USED, ()))
        self.assertFalse(matches_spec("macbook pro 14 m5 8 gb 256", self.m5, CONDITION_USED, (), allow_partial=True))

    def test_catalog_identify_is_exact_or_none(self):
        self.assertEqual(self.cat.identify('MacBook Air M5 13" 16GB/512GB').config_id, AIR)
        self.assertIsNone(self.cat.identify('MacBook Air M5 13" 8GB/256GB'))


class CatalogEvidenceTests(unittest.TestCase):
    """Cada configuración 'verified' debe aparecer en alguna fuente real (fixture) o estar marcada 'unverified'."""

    def real_titles(self) -> list[str]:
        titles = []
        for name in ("apple_air.html", "apple_pro.html"):
            titles += [text for _, text in apple_items(read_text_file(FIXTURES / "real" / (name + ".gz")))]
        for name in ("mm_air.html", "mm_pro.html"):
            titles += [r.name for r in offer_records(json_ld_objects(read_text_file(FIXTURES / "real" / (name + ".gz"))), "https://www.mediamarkt.be")]
        for name in ("cb_cat_air5.html", "cb_cat_pro2.html"):
            body = read_text_file(FIXTURES / "real" / (name + ".gz"))
            titles += [u.rsplit("/", 1)[-1][:-5] for u in re.findall(r'href="(https://www\.coolblue\.be/(?:fr|en|nl)/(?:produit|product)/\d+/[^"]+)"', body)]
        for name in ("cc_cat_p1.html", "cc_cat_p2.html"):
            titles += [c.slug for c in parse_cards(read_text_file(FIXTURES / "real" / (name + ".gz")))]
        return titles

    def test_every_verified_config_exists_in_a_real_source(self):
        titles = self.real_titles()
        for spec in load_cfg().catalog:
            self.assertIn(spec.status, ("verified", "unverified"))
            if spec.is_verified:
                self.assertTrue(spec.verified_on and spec.availability_note, spec.config_id)
                self.assertTrue(any(matches_spec(t, spec, CONDITION_NEW, (), allow_partial=True) for t in titles),
                                "%s no aparece en ninguna fixture real" % spec.config_id)

    def test_unverified_configs_are_not_queried_by_default(self):
        spec = ProductSpec("air", 13, "m5", 24, 1024, status="unverified")
        catalog = Catalog([spec, *load_cfg().catalog])
        self.assertNotIn(spec.config_id, [s.config_id for s in catalog.verified()])


if __name__ == "__main__":
    unittest.main()
