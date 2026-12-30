"""Informe: secciones A-D, Markdown sin cursiva/---/tablas, HTML con tablas y SVG, tiendas caídas con motivo, nunca datos antiguos."""
import re
import unittest

from support import AIR, PRO_M5, load_cfg, obs
from tracker.analysis import analyse
from tracker.report import SEPARATOR, build_report, chart_line, eur, sparkline, svg_chart

MODES = {"Coolblue": "scraper", "MediaMarkt": "scraper", "Cash Converters": "scraper", "Krefel": "scraper", "Amazon": "link_only", "Fnac": "official_feed"}
CAT = load_cfg().catalog


def make_history(days: int = 4):
    rows = []
    for i in range(days):
        day = "2026-12-%02d" % (27 + i)
        rows += [obs("Coolblue", AIR, 1400.0 - 20 * i, day=day, title="Apple MacBook Air 13 Pouces M5 16 Go/512 Go Minuit AZERTY", variant="AZERTY"),
                 obs("MediaMarkt", AIR, 1450.0, day=day, variant="AZERTY"),
                 obs("Cash Converters", AIR, 1100.0 + 10 * i, condition="segunda_mano", variant="Evere #1", day=day)]
    today = "2026-12-%02d" % (27 + days - 1)
    rows += [obs("Krefel", AIR, None, status="pending", day=today, verified=False, note="robots.txt no legible"),
             obs("Amazon", AIR, None, status="link_only", day=today, verified=False, variant="B0GR1YQD11"),
             obs("Fnac", AIR, None, status="pending_official_source", day=today, verified=False),
             obs("Coolblue", PRO_M5, 2019.0, day=today)]
    return rows, "run-" + today


def build(days=4, rows=None):
    history, run_id = make_history(days) if rows is None else rows
    analysis = analyse(history, run_id, MODES, [AIR, PRO_M5])
    return build_report(analysis, CAT, [o for o in history if o.run_id == run_id]), analysis


class ReportTests(unittest.TestCase):
    def test_sections_a_to_d_and_summary_content(self):
        report, _ = build()
        md = report.markdown
        for heading in ("## A) Resumen general", "## B) Comparativa por configuración", "## C) Evolución de precios", "## D) Mejores oportunidades"):
            self.assertIn(heading, md)
        self.assertIn("**Fecha del informe:** 30/12/2026", md)
        self.assertIn("**Configuraciones consultadas:** 2", md)
        self.assertIn("**Tiendas que respondieron bien:** 3 de 4 consultadas", md)     # Coolblue, MediaMarkt, Cash Converters; Krefel pendiente
        self.assertIn("**Variación general frente al día anterior:**", md)
        self.assertIn("1.340 € en Coolblue", md)                                        # mejor precio nuevo
        self.assertIn("1.130 € en Cash Converters", md)                                 # mejor precio usado, por separado
        for title in ("Han bajado de precio", "Han subido de precio", "Sin cambios", "Nuevas ofertas", "Desaparecidos"):
            self.assertIn(title, md)

    def test_markdown_formatting_rules(self):
        md = build()[0].markdown
        self.assertNotIn("|", md)                                                       # sin tablas
        self.assertNotIn("---", md)                                                     # sin líneas ---
        self.assertIn(SEPARATOR, md)
        self.assertEqual(SEPARATOR, "➖➖➖➖➖➖➖➖➖➖➖➖➖➖")
        no_links = re.sub(r"\]\([^)]*\)", "]", md)                                      # las URLs pueden llevar _
        self.assertNotIn("_", no_links)
        self.assertIsNone(re.search(r"(?<![\*\w])\*(?!\*)\S", no_links))               # ninguna cursiva *x*
        self.assertIn("•", md)
        self.assertRegex(md, r"\[ficha\]\(https://")

    def test_new_and_used_are_separate_sections(self):
        md = build()[0].markdown
        self.assertLess(md.index("### Nuevos"), md.index("### Segunda mano"))
        new_block = md[md.index("### Nuevos"):md.index("### Segunda mano")]
        self.assertNotIn("Cash Converters", new_block)
        used_block = md[md.index("### Segunda mano"):md.index(SEPARATOR, md.index("### Segunda mano"))]
        self.assertIn("Cash Converters", used_block)
        self.assertNotIn("Coolblue", used_block)

    def test_comparison_sorted_lowest_price_first_with_daily_variation(self):
        md = build()[0].markdown
        block = md[md.index("**MacBook Air 13\" M5 · 16 GB / 512 GB**"):]
        self.assertLess(block.index("**Coolblue**"), block.index("**MediaMarkt**"))
        self.assertIn("−20 € (−1,5 %) vs 29/12/2026", block)

    def test_stores_without_reading_listed_with_reason_and_link(self):
        md = build()[0].markdown
        section = md[md.index("## F) Tiendas sin lectura hoy"):]
        self.assertIn("**Krefel**", section)
        self.assertIn("robots.txt no legible", section)
        self.assertIn("**Fnac** · pendiente de fuente oficial", section)
        self.assertIn("**Amazon** · solo enlace", section)
        self.assertIn("https://example.test/amazon/", section)
        self.assertNotRegex(section, r"Amazon.*\d\s?€")                                  # solo enlace: sin precio

    def test_failed_store_never_shows_old_price_as_current(self):
        history, run_id = make_history(4)
        history = [o for o in history if not (o.store == "MediaMarkt" and o.run_id == run_id)]
        history.append(obs("MediaMarkt", AIR, None, status="blocked", day="2026-12-30", verified=False, note="HTTP 403 + reto anti-bot/WAF (no se intenta superar)"))
        report, _ = build(rows=(history, run_id))
        md = report.markdown
        table = md[md.index("## B)"):md.index("## C)")]
        self.assertNotIn("MediaMarkt", table)                                           # 1.450 € de ayer NO aparece como precio actual
        self.assertIn("**MediaMarkt** · reto anti-bot", md[md.index("## F)"):])
        self.assertIn("2 de 4", md)
        self.assertNotIn("1.450", report.html[report.html.index("<h3>B)"):report.html.index("<h3>C)")])

    def test_html_has_tables_and_inline_svg_chart(self):
        html_doc = build()[0].html
        self.assertIn("<table", html_doc)
        for header in ("Tienda", "Producto", "Precio actual", "Variación diaria"):
            self.assertIn("<th", html_doc)
            self.assertIn(header, html_doc)
        self.assertIn("<svg", html_doc)
        self.assertIn("<polyline", html_doc)
        self.assertIn('href="https://example.test/coolblue/', html_doc)

    def test_chart_text_and_sparkline(self):
        md = build()[0].markdown
        section = md[md.index("## E) Evolución 30 días"):md.index("## F)")]
        self.assertRegex(section, r"[▁▂▃▄▅▆▇█]{4}")
        self.assertIn("mín 1.340 €", section)
        self.assertIn("máx 1.400 €", section)
        self.assertEqual(sparkline([1, 2, 3, 4, 5, 6, 7, 8]), "▁▂▃▄▅▆▇█")
        self.assertEqual(sparkline([5, 5, 5]), "▄▄▄")

    def test_insufficient_history_is_stated_clearly_and_not_invented(self):
        report, _ = build(days=1)
        self.assertIn("histórico insuficiente", report.markdown)
        self.assertNotRegex(report.markdown, r"[▁▂▃▅▆▇█]{3}")
        self.assertIn("histórico insuficiente", report.html)
        self.assertNotIn("<polyline", report.html)
        self.assertIn("sin día anterior", report.markdown)

    def test_suspicious_price_warned_and_not_best(self):
        history, run_id = make_history(4)
        history.append(obs("Krefel", AIR, 600.0, day="2026-12-30", verified=False, suspicious=True, note="PRECIO ANORMAL: 600"))
        md = build(rows=(history, run_id))[0].markdown
        self.assertIn("PRECIO ANORMAL", md.split("## B)")[0])
        self.assertNotIn("600 €", md[md.index("## B)"):md.index("## C)")])

    def test_opportunities_list_savings_and_links(self):
        history = [obs("Coolblue", AIR, p, day=d) for d, p in (("2026-12-20", 1500.0), ("2026-12-25", 1500.0), ("2026-12-29", 1500.0), ("2026-12-30", 1300.0))]
        report, _ = build(rows=(history, "run-2026-12-30"))
        section = report.markdown[report.markdown.index("## D)"):report.markdown.index("## E)")]
        self.assertIn("ahorras 200 €", section)
        self.assertIn("[ver ficha](https://example.test/coolblue/", section)

    def test_subject_and_euro_format(self):
        report, _ = build()
        self.assertIn("30/12/2026", report.subject)
        self.assertEqual((eur(1339.0), eur(1099.99), eur(None)), ("1.339 €", "1.099,99 €", "—"))

    def test_svg_chart_standalone(self):
        _, analysis = build()
        svg = svg_chart([g for g in analysis.groups if g.config_id == AIR], "Air", analysis.run_date)
        self.assertTrue(svg.startswith("<svg"))
        self.assertEqual(svg.count("<polyline"), 2)                                     # nuevo y segunda mano, series separadas
        self.assertIn("#1f5fbf", svg)
        self.assertIn("#c25b00", svg)
        self.assertIn("histórico insuficiente", chart_line(analysis.groups[-1], "X"))


if __name__ == "__main__":
    unittest.main()
