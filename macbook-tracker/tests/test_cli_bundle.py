"""CLI (report, stats, backup, export/import, migrate-legacy) y bundle autoejecutable."""
import contextlib
import io
import os
import subprocess
import sys
import tempfile
import unittest

from support import FIXTURES, MANIFEST, ROOT
from tracker.cli import main


def cli(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = main(list(argv))
    return code, out.getvalue(), err.getvalue()


class CliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = os.path.join(self.tmp.name, "p.db")
        self.cfg = ["--config-dir", str(ROOT / "config"), "--db", self.db]

    def test_run_with_fixtures_then_report_stats_and_backups(self):
        code, out, _ = cli(*self.cfg, "run", "--no-mail", "--fixtures", str(MANIFEST), "--out-dir", self.tmp.name)
        self.assertEqual(code, 0)
        self.assertIn("1.099,99 €", out)
        self.assertTrue(os.path.exists(os.path.join(self.tmp.name, "informe-2026-12-30.md")) or any(n.startswith("informe-") for n in os.listdir(self.tmp.name)))
        code, out, _ = cli(*self.cfg, "report", "--format", "md")
        self.assertEqual(code, 0)
        self.assertIn("## A) Resumen general", out)
        code, out, _ = cli(*self.cfg, "stats", "--config", "mba-13-m5-16-512")
        self.assertEqual(code, 0)
        self.assertIn("nuevo", out)
        self.assertIn("segunda_mano", out)
        self.assertIn("1.299 €", out)
        csv_path = os.path.join(self.tmp.name, "obs.csv")
        self.assertEqual(cli(*self.cfg, "export-csv", csv_path)[0], 0)
        other = ["--config-dir", str(ROOT / "config"), "--db", os.path.join(self.tmp.name, "otra.db")]
        self.assertIn("importadas", cli(*other, "import-csv", csv_path)[1])
        self.assertIn("0 filas nuevas", cli(*other, "import-csv", csv_path)[1])
        self.assertEqual(cli(*self.cfg, "backup", "--out", os.path.join(self.tmp.name, "copias"))[0], 0)
        self.assertTrue(os.path.exists(os.path.join(self.tmp.name, "copias", "prices-backup.db")))

    def test_db_option_accepted_after_subcommand(self):
        db = os.path.join(self.tmp.name, "despues.db")
        code, out, _ = cli("run", "--no-mail", "--only", "apple", "--fixtures", str(MANIFEST), "--db", db, "--out-dir", self.tmp.name)
        self.assertEqual(code, 0)
        self.assertTrue(os.path.exists(db))

    def test_migrate_legacy_command(self):
        code, out, _ = cli(*self.cfg, "migrate-legacy", str(FIXTURES / "legacy_history_sample.csv"))
        self.assertEqual(code, 0)
        self.assertIn("migrado: 3 filas (1 sin precio)", out)

    def test_unknown_store_in_only_is_usage_error(self):
        code, _, err = cli(*self.cfg, "run", "--dry-run", "--only", "inexistente", "--fixtures", str(MANIFEST))
        self.assertEqual(code, 64)
        self.assertIn("desconocida", err)

    def test_report_on_empty_db_fails_cleanly(self):
        self.assertEqual(cli(*self.cfg, "report")[0], 1)


class BundleTests(unittest.TestCase):
    def test_bundle_runs_help_and_dry_run_against_fixtures(self):
        with tempfile.TemporaryDirectory() as tmp:
            bundle = os.path.join(tmp, "tracker_bundle.py")
            subprocess.run([sys.executable, str(ROOT / "tools" / "bundle.py"), "--out", bundle], check=True, capture_output=True)
            help_run = subprocess.run([sys.executable, bundle, "--help"], capture_output=True, text=True, cwd=tmp)
            self.assertEqual(help_run.returncode, 0, help_run.stderr)
            self.assertIn("run", help_run.stdout)
            dry = subprocess.run([sys.executable, bundle, "run", "--dry-run", "--only", "apple", "--fixtures", str(MANIFEST)], capture_output=True, text=True, cwd=tmp)
            self.assertEqual(dry.returncode, 0, dry.stderr)
            self.assertIn("1.429 €", dry.stdout)
            self.assertIn("2.329 €", dry.stdout)
            self.assertEqual(os.listdir(tmp), ["tracker_bundle.py"])     # sin config/ ni base creada: usa la configuración embebida
            with open(bundle, encoding="utf-8") as handle:
                self.assertNotRegex(handle.read(), r"(?m)^\s*(from|import) tracker")


if __name__ == "__main__":
    unittest.main()
