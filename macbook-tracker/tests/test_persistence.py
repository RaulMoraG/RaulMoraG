"""Persistencia y recuperación: guardado atómico, una ejecución por jornada, fusión de copias, comprobación de archivos .db
y ciclo completo «restaurar de Drive -> ejecutar -> subir» simulado con carpetas, sin duplicar ni perder histórico."""
import datetime as dt
import os
import shutil
import sqlite3
import tempfile
import unittest
from unittest import mock

from support import AIR, MANIFEST, PRO_M6, load_cfg, obs
from tracker.models import RequestRecord
from tracker.net.offline import ManifestFetcher
from tracker.pipeline import PipelineOptions, run_pipeline
from tracker.storage import Storage, inspect_db
from tracker.timeutil import format_utc


def rows_of(db_path: str) -> int:
    conn = sqlite3.connect(db_path)
    try:
        return conn.execute("SELECT COUNT(*) FROM observations").fetchone()[0]
    finally:
        conn.close()


class AtomicSaveTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = os.path.join(self.tmp.name, "prices.db")
        self.rows = [obs("Coolblue", AIR, 1339.0), obs("Apple Store", AIR, 1429.0), obs("MediaMarkt", AIR, 1299.0)]
        self.requests = [RequestRecord("2026-12-30T06:00:00Z", "Coolblue", "https://x.test/", 200, "ok", "", 5)]

    def test_failure_in_the_middle_leaves_no_partial_run(self):
        storage = Storage(self.db)
        real_conn = storage.conn
        calls = {"n": 0}

        class FailingConn:
            """Conexión que falla al insertar la 3.ª observación (simula disco lleno / corte a mitad de guardado)."""

            def __getattr__(self, name):
                return getattr(real_conn, name)

            def execute(self, sql, *args):
                if sql.lstrip().startswith("INSERT OR IGNORE INTO observations"):
                    calls["n"] += 1
                    if calls["n"] == 3:
                        raise sqlite3.OperationalError("disco lleno (simulado)")
                return real_conn.execute(sql, *args)

        storage.conn = FailingConn()
        with self.assertRaises(sqlite3.OperationalError):
            storage.save_run("run-20261230", "2026-12-30T06:00:00Z", "test", self.rows, self.requests, "2026-12-30T06:01:00Z")
        storage.conn = real_conn
        self.assertEqual(storage.conn.execute("SELECT COUNT(*) FROM observations").fetchone()[0], 0)
        self.assertEqual(storage.conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0], 0)
        self.assertEqual(storage.conn.execute("SELECT COUNT(*) FROM request_log").fetchone()[0], 0)
        # el reintento posterior funciona y deja los datos completos una sola vez
        self.assertEqual(storage.save_run("run-20261230", "2026-12-30T06:00:00Z", "test", self.rows, self.requests, "2026-12-30T06:01:00Z"), 3)
        storage.close()
        self.assertEqual(rows_of(self.db), 3)

    def test_repeating_the_same_run_id_does_not_duplicate(self):
        storage = Storage(self.db)
        self.assertEqual(storage.save_run("run-20261230", "2026-12-30T06:00:00Z", "t", self.rows, [], "2026-12-30T06:01:00Z"), 3)
        self.assertEqual(storage.save_run("run-20261230", "2026-12-30T06:00:00Z", "t", self.rows, [], "2026-12-30T06:01:00Z"), 0)
        self.assertEqual(storage.conn.execute("SELECT COUNT(*) FROM observations").fetchone()[0], 3)
        storage.close()

    def test_observations_stay_immutable_after_save_run(self):
        storage = Storage(self.db)
        storage.save_run("run-20261230", "2026-12-30T06:00:00Z", "t", self.rows, [], "2026-12-30T06:01:00Z")
        with self.assertRaises(sqlite3.DatabaseError):
            storage.conn.execute("UPDATE observations SET price_eur = 1")
        with self.assertRaises(sqlite3.DatabaseError):
            storage.conn.execute("DELETE FROM observations")
        storage.close()


class DbCheckAndMergeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = self.tmp.name

    def make_db(self, name: str, days: list[str]) -> str:
        path = os.path.join(self.dir, name)
        storage = Storage(path)
        for day in days:
            storage.save_run("run-" + day.replace("-", ""), day + "T06:00:00Z", "t",
                             [obs("Coolblue", AIR, 1339.0, day=day), obs("Apple Store", AIR, 1429.0, day=day)], [], day + "T06:01:00Z")
        storage.close()
        return path

    def test_inspect_accepts_valid_and_rejects_missing_empty_truncated_and_foreign_files(self):
        good = self.make_db("good.db", ["2026-12-29", "2026-12-30"])
        info = inspect_db(good)
        self.assertEqual((info.ok, info.rows, info.runs), (True, 4, 2))
        self.assertFalse(inspect_db(os.path.join(self.dir, "nope.db")).ok)
        empty = os.path.join(self.dir, "empty.db")
        open(empty, "wb").close()
        self.assertFalse(inspect_db(empty).ok)
        truncated = os.path.join(self.dir, "trunc.db")
        with open(good, "rb") as src, open(truncated, "wb") as dst:
            dst.write(src.read()[:5000])
        self.assertFalse(inspect_db(truncated).ok)
        junk = os.path.join(self.dir, "junk.db")
        with open(junk, "wb") as handle:
            handle.write(b"esto no es sqlite" * 200)
        self.assertFalse(inspect_db(junk).ok)
        other = os.path.join(self.dir, "other.db")
        conn = sqlite3.connect(other)
        conn.execute("CREATE TABLE cosas (a)")
        conn.commit()
        conn.close()
        self.assertIn("faltan tablas", inspect_db(other).error)

    def test_merge_is_idempotent_and_keeps_existing_rows(self):
        main = self.make_db("main.db", ["2026-12-29"])
        newer = self.make_db("newer.db", ["2026-12-29", "2026-12-30"])
        storage = Storage(main)
        first = storage.merge_db(newer)
        second = storage.merge_db(newer)
        storage.close()
        self.assertEqual((first.inserted, first.skipped_duplicates), (2, 2))
        self.assertEqual((second.inserted, second.skipped_duplicates), (0, 4))
        self.assertEqual(rows_of(main), 4)

    def test_merging_two_divergent_copies_gives_the_union_without_duplicates(self):
        a = self.make_db("a.db", ["2026-12-28", "2026-12-29"])
        b = self.make_db("b.db", ["2026-12-28", "2026-12-30"])
        storage = Storage(a)
        storage.merge_db(b)
        days = sorted(r[0][:10] for r in storage.conn.execute("SELECT DISTINCT observed_at FROM observations"))
        storage.close()
        self.assertEqual(days, ["2026-12-28", "2026-12-29", "2026-12-30"])
        self.assertEqual(rows_of(a), 6)


class DailyCycleTests(unittest.TestCase):
    """Simula varios días de la tarea en la nube: cada día arranca de cero, restaura la copia de «Drive», ejecuta y vuelve a subir."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.drive = os.path.join(self.tmp.name, "drive")
        os.makedirs(self.drive)
        self.cfg = load_cfg()

    def latest_generation(self):
        valid = [(inspect_db(os.path.join(self.drive, f)), f) for f in sorted(os.listdir(self.drive))]
        valid = [(c, f) for c, f in valid if c.ok]
        return max(valid, key=lambda t: (t[0].rows, t[1]))[1] if valid else None

    def task_day(self, day: str, hour: str = "06:00:00", crash_after_run: bool = False, crash_before_run: bool = False):
        """Una ejecución de la tarea: directorio de trabajo NUEVO (sesión efímera) + restaurar + run --once-per-day + subir."""
        work = tempfile.mkdtemp(dir=self.tmp.name)
        db = os.path.join(work, "prices.db")
        generation = self.latest_generation()
        if generation:
            shutil.copy(os.path.join(self.drive, generation), db)
        before = inspect_db(db).rows if generation else 0
        if crash_before_run:
            return None
        fetcher = ManifestFetcher(MANIFEST)
        options = PipelineOptions(db_path=db, send_mail=False, out_dir=os.path.join(work, "out"), fetcher=fetcher, sleeper=lambda s: None,
                                  once_per_day=True, trigger="scheduled-task", clock=lambda: dt.datetime.fromisoformat(day + "T" + hour + "+00:00"))
        result = run_pipeline(self.cfg, options, {})
        if crash_after_run:
            return result                              # la sesión muere ANTES de subir: Drive no recibe nada
        after = inspect_db(db)
        assert after.ok and after.rows >= before, "no se sube una copia más pobre que la restaurada"
        shutil.copy(db, os.path.join(self.drive, "prices-%s-n%06d.db" % (day.replace("-", ""), after.rows)))
        return result

    def test_five_days_with_failures_and_repeats_never_lose_or_duplicate_history(self):
        first = self.task_day("2026-12-26")
        per_day = len(first.observations)
        self.assertGreater(per_day, 10)
        self.task_day("2026-12-27")
        self.task_day("2026-12-27", hour="07:30:00")                    # repetición manual el mismo día: se reutiliza
        crashed = self.task_day("2026-12-28", crash_after_run=True)     # la sesión muere antes de subir
        self.assertIsNotNone(crashed)
        self.task_day("2026-12-28")                                     # el día siguiente lo reintenta desde la copia previa
        self.task_day("2026-12-29")
        final = self.latest_generation()
        db = os.path.join(self.drive, final)
        self.assertEqual(rows_of(db), per_day * 4)                      # 4 jornadas distintas, cada una UNA vez
        conn = sqlite3.connect(db)
        days = [r[0] for r in conn.execute("SELECT substr(observed_local,1,10) FROM observations GROUP BY 1 ORDER BY 1")]
        per_run = [r[0] for r in conn.execute("SELECT COUNT(*) FROM observations GROUP BY run_id")]
        conn.close()
        self.assertEqual(days, ["2026-12-26", "2026-12-27", "2026-12-28", "2026-12-29"])
        self.assertEqual(set(per_run), {per_day})

    def test_repeat_same_day_reuses_run_without_visiting_any_store(self):
        self.task_day("2026-12-30")
        calls = []
        real = ManifestFetcher.__call__

        def spy(self_, url, *a, **k):
            calls.append(url)
            return real(self_, url, *a, **k)

        with mock.patch.object(ManifestFetcher, "__call__", spy):
            again = self.task_day("2026-12-30", hour="09:00:00")
        self.assertTrue(again.reused)
        self.assertEqual(calls, [])                                     # cero peticiones
        self.assertEqual(again.exit_code, 0)
        self.assertIn("Apple Store", again.report.markdown)             # y el informe sigue saliendo

    def test_report_after_restore_compares_with_previous_day(self):
        self.task_day("2026-12-29")
        today = self.task_day("2026-12-30")
        self.assertEqual(today.analysis.previous_run_date, "2026-12-29")
        self.assertFalse(today.reused)

    def test_previous_day_ignores_a_same_day_extra_run(self):
        """Dos ejecuciones el mismo día (sin --once-per-day): «día anterior» sigue siendo el día anterior, no la primera de hoy."""
        cfg, tmp = self.cfg, self.tmp.name
        db = os.path.join(tmp, "x.db")

        def go(day, hour):
            options = PipelineOptions(db_path=db, send_mail=False, out_dir=os.path.join(tmp, "o"), fetcher=ManifestFetcher(MANIFEST),
                                      sleeper=lambda s: None, clock=lambda: dt.datetime.fromisoformat("%sT%s+00:00" % (day, hour)))
            return run_pipeline(cfg, options, {})
        go("2026-12-29", "06:00:00")
        go("2026-12-30", "06:00:00")
        third = go("2026-12-30", "10:00:00")
        self.assertEqual(third.analysis.previous_run_date, "2026-12-29")


if __name__ == "__main__":
    unittest.main()


class GenerationTests(unittest.TestCase):
    def test_names_and_preference_order(self):
        from tracker.storage import generation_name, generation_order
        self.assertEqual(generation_name(36, "20261231T070746Z"), "prices-20261231T070746Z-n000036.db")
        titles = ["prices-20261230T100000Z-n000036.db", "prices-20261231T070000Z-n000072.db", "prices-20261231T070100Z-n000072.db",
                  "price-history.csv", "prices-20261229T100000Z-n000010.db", "informe-2026-12-31.md", "prices-bad.db"]
        self.assertEqual(generation_order(titles), ["prices-20261231T070100Z-n000072.db", "prices-20261231T070000Z-n000072.db",
                                                    "prices-20261230T100000Z-n000036.db", "prices-20261229T100000Z-n000010.db"])
        self.assertEqual(generation_order([]), [])

    def test_cli_helpers(self):
        from tracker import cli
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "p.db")
            storage = Storage(db)
            storage.save_run("run-20261230", "2026-12-30T06:00:00Z", "t", [obs("Coolblue", AIR, 1339.0)], [], "2026-12-30T06:01:00Z")
            storage.close()
            with mock.patch("builtins.print") as shown:
                self.assertEqual(cli.main(["generation-name", db]), 0)
            self.assertRegex(shown.call_args[0][0], r"^prices-\d{8}T\d{6}Z-n000001\.db$")
            self.assertEqual(cli.main(["generation-name", os.path.join(tmp, "no.db")]), 1)
            self.assertEqual(cli.main(["db-check", db, "--min-rows", "2"]), 1)      # menos filas que el mínimo: se rechaza
            self.assertEqual(cli.main(["db-check", db, "--min-rows", "1"]), 0)


class LegacyContinuityTests(unittest.TestCase):
    """La migración del histórico antiguo debe ENLAZAR con las series de hoy (misma tienda, config, condición y variante)."""

    def test_migrated_coolblue_history_continues_into_todays_run(self):
        legacy = ('fecha,producto,tienda,estado,precio,pago_3_veces,verificado\n'
                  '2026-12-29,"MacBook Air M5 13"" 16GB/512GB",Coolblue,nuevo,1349.00,posible,sí\n'
                  '2026-12-29,"MacBook Air M5 13"" 16GB/512GB",Apple Store BE,nuevo,1429.00,no_confirmado,sí\n')
        with tempfile.TemporaryDirectory() as tmp:
            csv_path, db = os.path.join(tmp, "legacy.csv"), os.path.join(tmp, "p.db")
            with open(csv_path, "w", encoding="utf-8") as handle:
                handle.write(legacy)
            cfg = load_cfg()
            from tracker.pipeline import canonical_store_name
            storage = Storage(db)
            storage.upsert_products(cfg.catalog)
            storage.migrate_legacy(csv_path, cfg.catalog, canonical_store_name(cfg))
            variants = dict(storage.conn.execute("SELECT store_id, variant FROM observations").fetchall())
            storage.close()
            self.assertEqual(variants, {"coolblue": "AZERTY", "apple-store": ""})
            options = PipelineOptions(db_path=db, send_mail=False, out_dir=os.path.join(tmp, "o"), fetcher=ManifestFetcher(MANIFEST),
                                      sleeper=lambda s: None, once_per_day=True, clock=lambda: dt.datetime.fromisoformat("2026-12-30T06:00:00+00:00"))
            result = run_pipeline(cfg, options, {})
            series = {(s.obs.store, s.obs.config_id): s for g in result.analysis.groups for s in g.series}
            cool = series[("Coolblue", AIR)]
            self.assertEqual((cool.label, cool.previous_price, cool.delta_eur), ("bajo", 1349.0, -10.0))   # 1349 -> 1339, enlazado
            self.assertEqual(series[("Apple Store", AIR)].label, "sin_cambios")
