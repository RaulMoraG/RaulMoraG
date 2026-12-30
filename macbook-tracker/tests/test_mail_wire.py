"""Correo por el CABLE: un servidor SMTP real (sockets, protocolo EHLO/MAIL/RCPT/DATA) recibe el mensaje que construye el mailer.
Comprueba estructura MIME, tabla, enlaces, gráficos PNG incrustados (cid) y que el PNG es un PNG válido."""
import datetime as dt
import email
import os
import socket
import struct
import tempfile
import threading
import unittest
import zlib
from email import policy

from support import AIR, MANIFEST, load_cfg
from tracker.mailer import build_test_report, deliver, send_test_mail
from tracker.net.offline import ManifestFetcher
from tracker.pipeline import PipelineOptions, run_pipeline
from tracker.pngchart import PNG_SIGNATURE, render_line_chart_png


class FakeSmtpServer(threading.Thread):
    """Servidor SMTP mínimo en 127.0.0.1 (sin TLS ni autenticación) que guarda los mensajes recibidos."""

    def __init__(self) -> None:
        super().__init__(daemon=True)
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(1)
        self.port = self.sock.getsockname()[1]
        self.messages: list[bytes] = []
        self.commands: list[str] = []

    def run(self) -> None:
        conn, _ = self.sock.accept()
        reader = conn.makefile("rb")
        conn.sendall(b"220 fake.local ESMTP listo\r\n")
        while True:
            line = reader.readline()
            if not line:
                break
            text = line.decode("ascii", "replace").strip()
            self.commands.append(text.split(" ")[0].upper())
            verb = text.upper()
            if verb.startswith("EHLO"):
                conn.sendall(b"250-fake.local\r\n250-8BITMIME\r\n250 SIZE 10485760\r\n")
            elif verb.startswith(("MAIL", "RCPT", "RSET", "NOOP")):
                conn.sendall(b"250 ok\r\n")
            elif verb == "DATA":
                conn.sendall(b"354 termina con <CRLF>.<CRLF>\r\n")
                data = b""
                while True:
                    row = reader.readline()
                    if row == b".\r\n":
                        break
                    data += row[1:] if row.startswith(b"..") else row
                self.messages.append(data)
                conn.sendall(b"250 aceptado\r\n")
            elif verb == "QUIT":
                conn.sendall(b"221 adios\r\n")
                break
            else:
                conn.sendall(b"502 no implementado\r\n")
        conn.close()
        self.sock.close()


def decode_png(data: bytes) -> tuple[int, int, bytes]:
    """Decodifica lo mínimo de un PNG RGB propio: valida firma, CRC de cada bloque y tamaño de los datos. -> (ancho, alto, píxeles)."""
    assert data[:8] == PNG_SIGNATURE, "firma PNG incorrecta"
    pos, header, idat = 8, None, b""
    while pos < len(data):
        (length,) = struct.unpack(">I", data[pos:pos + 4])
        kind, body = data[pos + 4:pos + 8], data[pos + 8:pos + 8 + length]
        (crc,) = struct.unpack(">I", data[pos + 8 + length:pos + 12 + length])
        assert crc == zlib.crc32(kind + body) & 0xFFFFFFFF, "CRC incorrecto en %r" % kind
        if kind == b"IHDR":
            header = struct.unpack(">IIBBBBB", body)
        elif kind == b"IDAT":
            idat += body
        pos += 12 + length
    width, height = header[0], header[1]
    raw = zlib.decompress(idat)
    assert len(raw) == height * (1 + 3 * width), "tamaño de datos inesperado"
    return width, height, b"".join(raw[y * (1 + 3 * width) + 1:(y + 1) * (1 + 3 * width)] for y in range(height))


class PngTests(unittest.TestCase):
    def test_png_is_valid_and_draws_both_series_colors(self):
        png = render_line_chart_png([("#1f5fbf", [(1, 1500), (15, 1400), (30, 1339)]), ("#c25b00", [(1, 1300), (30, 1100)])], 1, 30)
        width, height, pixels = decode_png(png)
        self.assertEqual((width, height), (560, 190))
        found = {pixels[i:i + 3] for i in range(0, len(pixels), 3)}
        self.assertIn(bytes((0x1f, 0x5f, 0xbf)), found)
        self.assertIn(bytes((0xc2, 0x5b, 0x00)), found)
        self.assertGreater(len(found), 3)


class WireTests(unittest.TestCase):
    def setUp(self):
        self.server = FakeSmtpServer()
        self.server.start()
        self.env = {"SMTP_HOST": "127.0.0.1", "SMTP_PORT": str(self.server.port), "SMTP_STARTTLS": "0", "MAIL_FROM": "bot@example.test",
                    "MAIL_TO": "yo@example.test"}
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def parse(self) -> email.message.EmailMessage:
        self.server.join(timeout=10)
        self.assertEqual(len(self.server.messages), 1)
        self.assertEqual([c for c in self.server.commands if c in ("EHLO", "MAIL", "RCPT", "DATA", "QUIT")][:4], ["EHLO", "MAIL", "RCPT", "DATA"])
        return email.message_from_bytes(self.server.messages[0], policy=policy.default)

    def test_test_mail_arrives_with_table_link_and_inline_png(self):
        ok, detail = send_test_mail(self.env)
        self.assertTrue(ok, detail)
        message = self.parse()
        self.assertEqual(message.get_content_type(), "multipart/alternative")
        html_part = message.get_body(("html",))
        html = html_part.get_content()
        self.assertIn("<table", html)
        self.assertIn('href="https://www.coolblue.be/"', html)
        self.assertIn('src="cid:chart-prueba"', html)
        related = [p for p in message.walk() if p.get_content_type() == "image/png"]
        self.assertEqual(len(related), 1)
        self.assertEqual(related[0]["Content-ID"], "<chart-prueba>")
        decode_png(related[0].get_content())                       # el PNG que llega es válido

    def test_real_report_after_two_days_has_one_png_per_configuration_and_every_cid_resolves(self):
        cfg = load_cfg()
        db = os.path.join(self.tmp.name, "p.db")
        for day, price in (("2026-12-29", None), ("2026-12-30", None)):
            options = PipelineOptions(db_path=db, send_mail=False, out_dir=os.path.join(self.tmp.name, "o"), fetcher=ManifestFetcher(MANIFEST),
                                      sleeper=lambda s: None, clock=lambda d=day: dt.datetime.fromisoformat(d + "T06:00:00+00:00"))
            result = run_pipeline(cfg, options, {})
        report = result.report
        self.assertGreaterEqual(len(report.images), 3)
        self.assertIn("<svg", report.html)                         # el HTML guardado conserva el SVG
        self.assertNotIn("<svg", report.html_email)                # el del correo usa PNG
        sent = deliver(report, self.env, os.path.join(self.tmp.name, "o"), True)
        self.assertTrue(sent.sent, sent.error)
        message = self.parse()
        html = message.get_body(("html",)).get_content()
        cids = {p["Content-ID"].strip("<>") for p in message.walk() if p.get_content_type() == "image/png"}
        referenced = {chunk.split('"')[0] for chunk in html.split('src="cid:')[1:]}
        self.assertEqual(cids, referenced)                         # ninguna imagen rota ni sobrante
        for png in (p.get_content() for p in message.walk() if p.get_content_type() == "image/png"):
            decode_png(png)
        self.assertGreaterEqual(html.count("<table"), 3)
        self.assertIn("coolblue.be", html)
        self.assertEqual(message["To"], "yo@example.test")

    def test_smtp_failure_does_not_lose_the_report(self):
        self.server.sock.close()
        env = {**self.env, "SMTP_PORT": "1"}                       # nadie escucha
        cfg = load_cfg()
        options = PipelineOptions(db_path=os.path.join(self.tmp.name, "p.db"), send_mail=True, out_dir=os.path.join(self.tmp.name, "o"),
                                  fetcher=ManifestFetcher(MANIFEST), sleeper=lambda s: None, clock=lambda: dt.datetime.fromisoformat("2026-12-30T06:00:00+00:00"))
        result = run_pipeline(cfg, options, env)
        self.assertFalse(result.delivery.sent)
        self.assertEqual(result.exit_code, 3)
        self.assertTrue(all(os.path.exists(p) for p in result.delivery.saved_paths))


if __name__ == "__main__":
    unittest.main()
