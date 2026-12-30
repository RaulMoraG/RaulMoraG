"""Correo: multipart texto+HTML, variables de entorno, sin credenciales no rompe y guarda el informe."""
import os
import tempfile
import unittest
from unittest import mock

from support import AIR, obs
from test_report import build
from tracker.mailer import build_message, deliver, settings_from_env

ENV = {"SMTP_HOST": "smtp.example.test", "SMTP_PORT": "2525", "SMTP_USER": "u", "SMTP_PASSWORD": "p", "MAIL_FROM": "bot@example.test",
       "MAIL_TO": "a@example.test, b@example.test", "SMTP_STARTTLS": "1"}


class MailerTests(unittest.TestCase):
    def setUp(self):
        self.report, _ = build()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def test_settings_from_env_and_missing(self):
        settings = settings_from_env(ENV)
        self.assertEqual((settings.host, settings.port, settings.recipients, settings.starttls), ("smtp.example.test", 2525, ["a@example.test", "b@example.test"], True))
        self.assertIsNone(settings_from_env({}))
        self.assertIsNone(settings_from_env({"SMTP_HOST": "x"}))
        self.assertFalse(settings_from_env({**ENV, "SMTP_STARTTLS": "0"}).starttls)

    def test_message_is_multipart_text_and_html(self):
        message = build_message(self.report, settings_from_env(ENV))
        self.assertEqual(message.get_content_type(), "multipart/alternative")
        types = [part.get_content_type() for part in message.iter_parts()]
        self.assertEqual(types[0], "text/plain")
        self.assertIn(types[1], ("text/html", "multipart/related"))     # related cuando el informe lleva gráficos PNG incrustados
        self.assertIn("## A) Resumen general", message.get_body(("plain",)).get_content())
        self.assertIn("<table", message.get_body(("html",)).get_content())
        self.assertEqual(message["To"], "a@example.test, b@example.test")

    def test_send_uses_starttls_login_and_send_message(self):
        smtp = mock.MagicMock()
        factory = mock.MagicMock(return_value=smtp)
        result = deliver(self.report, ENV, self.tmp.name, True, factory)
        self.assertTrue(result.sent)
        factory.assert_called_once_with("smtp.example.test", 2525, timeout=30)
        smtp.starttls.assert_called_once()
        smtp.login.assert_called_once_with("u", "p")
        smtp.send_message.assert_called_once()
        self.assertEqual(len(result.saved_paths), 2)

    def test_missing_credentials_saves_report_without_raising(self):
        result = deliver(self.report, {}, self.tmp.name, True)
        self.assertFalse(result.sent)
        self.assertIn("SMTP_HOST", result.error)
        names = sorted(os.path.basename(p) for p in result.saved_paths)
        self.assertEqual(names, ["informe-2026-12-30.html", "informe-2026-12-30.md"])
        with open(os.path.join(self.tmp.name, "informe-2026-12-30.md"), encoding="utf-8") as handle:
            self.assertEqual(handle.read(), self.report.markdown)

    def test_smtp_failure_does_not_raise_and_keeps_report(self):
        smtp = mock.MagicMock()
        smtp.send_message.side_effect = ConnectionRefusedError("rechazado")
        result = deliver(self.report, ENV, self.tmp.name, True, mock.MagicMock(return_value=smtp))
        self.assertFalse(result.sent)
        self.assertIn("ConnectionRefusedError", result.error)
        self.assertTrue(all(os.path.exists(p) for p in result.saved_paths))

    def test_no_mail_flag_only_saves(self):
        factory = mock.MagicMock()
        result = deliver(self.report, ENV, self.tmp.name, False, factory)
        factory.assert_not_called()
        self.assertEqual((result.sent, result.error), (False, ""))

    def test_no_credentials_in_source_code(self):
        import pathlib
        root = pathlib.Path(__file__).resolve().parent.parent
        text = "".join(p.read_text(encoding="utf-8") for p in (root / "tracker").rglob("*.py"))
        self.assertNotRegex(text, r"password\s*=\s*[\"'][^\"']+[\"']")
        self.assertFalse((root / ".env").exists())
        self.assertIn(".env", (root / ".gitignore").read_text())


if __name__ == "__main__":
    unittest.main()
