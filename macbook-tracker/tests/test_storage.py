"""SQLite: inmutabilidad, previous_price, importación idempotente, migración del histórico antiguo y copias."""
import csv
import os
import sqlite3
import tempfile
import unittest

from support import AIR, FIXTURES, PRO_M5, load_cfg, obs
from tracker.pipeline import canonical_store_name
from tracker.storage import Storage, slugify


def fresh() -> Storage:
    storage = Storage(":memory:")
    storage.upsert_products(load_cfg().catalog)
    return storage


def insert(storage: Storage, rows, day):
    run_id = "run-" + day
    at = day + "T06:00:00Z"
    storage.start_run(run_id, at)
    storage.insert_observations(run_id, rows, at)
    return run_id


class StorageTests(unittest.TestCase):
    def test_observations_are_immutable(self):
        storage = fresh()
        insert(storage, [obs(price=1339.0, run_id="run-2026-12-30")], "2026-12-30")
        with self.assertRaises(sqlite3.DatabaseError):
            storage.conn.execute("UPDATE observations SET price_eur = 1")
        with self.assertRaises(sqlite3.DatabaseError):
            storage.conn.execute("DELETE FROM observations")
        self.assertEqual(storage.conn.execute("SELECT price_eur FROM observations").fetchone()[0], 1339.0)

    def test_check_constraints(self):
        storage = fresh()
        insert(storage, [obs()], "2026-12-30")
        with self.assertRaises(sqlite3.IntegrityError):
            storage.conn.execute("INSERT INTO observations (run_id, observed_at, observed_local, store_id, config_id, condition, query_status) "
                                 "VALUES ('run-2026-12-30','x','x','a','b','otra','ok')")

    def test_previous_price_is_last_verified_before(self):
        storage = fresh()
        insert(storage, [obs(price=1400.0)], "2026-12-28")
        insert(storage, [obs(price=None, status="blocked")], "2026-12-29")          # día sin lectura: no cuenta
        insert(storage, [obs(price=1339.0)], "2026-12-30")
        rows = storage.fetch_observations()
        self.assertEqual([r.previous_price_eur for r in rows], [None, 1400.0, 1400.0])

    def test_same_natural_key_not_duplicated(self):
        storage = fresh()
        run_id = insert(storage, [obs(price=1339.0)], "2026-12-30")
        added = storage.insert_observations(run_id, [obs(price=1339.0)], "2026-12-30T06:00:00Z")
        self.assertEqual(added, 0)
        self.assertEqual(len(storage.fetch_observations()), 1)

    def test_csv_export_import_is_idempotent(self):
        source = fresh()
        insert(source, [obs(price=1400.0), obs("Cash Converters", AIR, 1099.99, condition="segunda_mano", variant="Evere #1")], "2026-12-29")
        insert(source, [obs(price=1339.0)], "2026-12-30")
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "obs.csv")
            self.assertEqual(source.export_csv(path), 3)
            target = fresh()
            first, second = target.import_csv(path), target.import_csv(path)
        self.assertEqual((first.inserted, first.skipped_duplicates), (3, 0))
        self.assertEqual((second.inserted, second.skipped_duplicates), (0, 3))
        a, b = source.fetch_observations(), target.fetch_observations()
        self.assertEqual([(o.store, o.condition, o.variant, o.price_eur, o.previous_price_eur) for o in a],
                         [(o.store, o.condition, o.variant, o.price_eur, o.previous_price_eur) for o in b])

    def test_backup_db_is_a_working_copy(self):
        storage = fresh()
        insert(storage, [obs()], "2026-12-30")
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "copia", "prices-backup.db")
            storage.backup_db(out)
            copy = Storage(out)
            self.assertEqual(len(copy.fetch_observations()), 1)
            copy.close()

    def test_persistent_file_survives_reopening(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "data", "prices.db")
            first = Storage(path)
            insert(first, [obs(price=1339.0)], "2026-12-30")
            first.close()
            second = Storage(path)
            self.assertEqual(len(second.fetch_observations()), 1)
            second.close()

    def test_slugify(self):
        self.assertEqual(slugify("Cash Converters"), "cash-converters")


class LegacyMigrationTests(unittest.TestCase):
    def migrate(self, storage):
        return storage.migrate_legacy(str(FIXTURES / "legacy_history_sample.csv"), load_cfg().catalog, canonical_store_name(load_cfg()))

    def test_sample_migrates_numeric_verified_prices_only(self):
        storage = fresh()
        report = self.migrate(storage)
        self.assertEqual((report.inserted, report.unpriced, report.unknown), (3, 1, 0))
        rows = {(o.store, o.config_id, o.condition): o for o in storage.fetch_observations()}
        apple = rows[("Apple Store", AIR, "nuevo")]
        self.assertEqual((apple.price_eur, apple.verified), (1429.0, True))
        cc = rows[("Cash Converters", PRO_M5, "segunda_mano")]
        self.assertEqual((cc.price_eur, cc.verified, cc.variant), (1499.99, True, "Etterbeek"))
        krefel = rows[("Krefel", AIR, "nuevo")]                                        # «1299-1429» es un rango, no un precio
        self.assertIsNone(krefel.price_eur)
        self.assertFalse(krefel.verified)
        self.assertIn("migración sin precio", krefel.note)
        self.assertIn("1299-1429", krefel.note)

    def test_migration_is_idempotent(self):
        storage = fresh()
        self.migrate(storage)
        again = self.migrate(storage)
        self.assertEqual((again.inserted, again.skipped_duplicates), (0, 3))
        self.assertEqual(len(storage.fetch_observations()), 3)

    def test_unverified_numeric_and_empty_prices_have_no_price(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "l.csv")
            with open(path, "w", encoding="utf-8", newline="") as handle:
                writer = csv.writer(handle)
                writer.writerow(["fecha", "producto", "tienda", "estado", "precio", "pago_3_veces", "verificado"])
                writer.writerow(["2026-12-28", 'MacBook Air M5 13" 16GB/512GB', "Coolblue.be", "nuevo", "1339", "no", "no"])
                writer.writerow(["2026-12-28", 'MacBook Air M5 13" 16GB/512GB', "MediaMarkt.be", "nuevo", "", "no", "no"])
                writer.writerow(["2026-12-28", "MacBook Air M4 13 16GB/512GB", "Coolblue.be", "nuevo", "1000", "no", "sí"])
            storage = fresh()
            report = storage.migrate_legacy(path, load_cfg().catalog, canonical_store_name(load_cfg()))
        self.assertEqual((report.inserted, report.unpriced, report.unknown), (2, 2, 1))
        self.assertTrue(all(o.price_eur is None for o in storage.fetch_observations()))

    def test_migrated_prices_feed_previous_price(self):
        storage = fresh()
        self.migrate(storage)
        insert(storage, [obs("Apple Store", AIR, 1399.0)], "2026-12-30")
        today = [o for o in storage.fetch_observations() if o.run_id == "run-2026-12-30"][0]
        self.assertEqual(today.previous_price_eur, 1429.0)


if __name__ == "__main__":
    unittest.main()
