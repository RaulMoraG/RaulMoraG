"""Informe: UN análisis, DOS salidas. HTML con tablas y SVG (para SMTP) y Markdown en lista (para tareas programadas).

El Markdown NO usa cursivas, guiones bajos de énfasis, líneas --- ni tablas. Separador: ➖➖➖➖➖➖➖➖➖➖➖➖➖➖.
Solo se muestran como «precio actual» lecturas verificadas de ESTA ejecución; lo demás va a «sin lectura» con su motivo.
"""
from __future__ import annotations

import datetime as dt
import html
import re
from dataclasses import dataclass, field
from typing import Optional

from tracker.analysis import (Analysis, GroupAnalysis, LABEL_DOWN, LABEL_GONE, LABEL_NEW, LABEL_NO_STOCK, LABEL_SAME,
                              LABEL_SUSPICIOUS, LABEL_UP, Opportunity, SeriesAnalysis, StoreStatus)
from tracker.models import CONDITION_NEW, CONDITION_USED, Observation, STATUS_LINK_ONLY
from tracker.pngchart import render_line_chart_png
from tracker.products import Catalog

SEPARATOR = "➖➖➖➖➖➖➖➖➖➖➖➖➖➖"
SPARK = "▁▂▃▄▅▆▇█"
CONDITION_TITLES = {CONDITION_NEW: "Nuevos", CONDITION_USED: "Segunda mano"}
LINE_COLORS = {CONDITION_NEW: "#1f5fbf", CONDITION_USED: "#c25b00"}
CSS_TABLE = "border-collapse:collapse;width:100%;font-size:14px"
CSS_CELL = "border:1px solid #d0d7de;padding:6px 8px;text-align:left"
CSS_HEAD = CSS_CELL + ";background:#f3f5f7"


@dataclass
class Report:
    """Informe generado: asunto, HTML (con tablas y SVG) y Markdown (lista, sin tablas)."""

    subject: str
    html: str
    markdown: str
    run_date: str
    html_email: str = ""                                          # igual que html, pero con los gráficos como <img src="cid:...">
    images: dict[str, bytes] = field(default_factory=dict)       # cid -> PNG de cada gráfico (se adjuntan incrustados al enviar)


# ---------------------------------------------------------------------- formato
def eur(value: Optional[float]) -> str:
    """Euros al estilo belga: 1.339 € / 1.099,99 €."""
    if value is None:
        return "—"
    text = ("{:,.0f}" if float(value).is_integer() else "{:,.2f}").format(value)
    return text.replace(",", "X").replace(".", ",").replace("X", ".") + " €"


def signed_eur(value: float) -> str:
    """Importe con signo: +40 € / −40 €."""
    return ("+" if value > 0 else "−" if value < 0 else "±") + eur(abs(value))


def pct(value: Optional[float]) -> str:
    """Porcentaje con coma decimal y signo."""
    if value is None:
        return ""
    return ("+" if value > 0 else "−" if value < 0 else "±") + ("%.1f" % abs(value)).replace(".", ",") + " %"


def short_date(iso_day: str) -> str:
    """AAAA-MM-DD -> DD/MM/AAAA."""
    return dt.date.fromisoformat(iso_day).strftime("%d/%m/%Y") if iso_day else ""


def md_text(text: str) -> str:
    """Texto seguro para Markdown sin énfasis accidental (sin * ni _ ni tablas)."""
    return re.sub(r"\s+", " ", text.replace("*", "").replace("_", " ").replace("|", "/")).strip()


def variation_text(series: SeriesAnalysis) -> str:
    """Variación diaria legible, indicando la fecha del dato anterior; nunca inventa un anterior."""
    if series.previous_price is None or series.delta_eur is None:
        return "nueva oferta (sin lectura anterior)"
    if series.delta_eur == 0:
        return "sin cambios (vs %s)" % short_date(series.previous_date)
    return "%s (%s) vs %s" % (signed_eur(series.delta_eur), pct(series.delta_pct), short_date(series.previous_date))


def product_text(series: SeriesAnalysis, label: str) -> str:
    """Texto del producto: título de la tienda (o etiqueta del catálogo) más variante."""
    base = re.sub(r"\s+", " ", series.obs.title).strip() or label
    variant = series.obs.variant
    shown = base[:110].rstrip(" -·,")
    return shown + (" · " + variant if variant and variant.lower() not in base.lower() else "")


def _store_variant(series: SeriesAnalysis) -> str:
    """«Cash Converters Evere #123» si la serie tiene variante distintiva (artículo), si no solo la tienda."""
    variant = series.obs.variant
    return series.obs.store + (" " + variant if variant and variant != "AZERTY" else "")


def spec_label(catalog: Catalog, config_id: str) -> str:
    """Etiqueta legible de una configuración."""
    spec = catalog.get(config_id)
    return spec.display_name if spec else config_id


# ---------------------------------------------------------------------- gráfico
def sparkline(values: list[float]) -> str:
    """Mini gráfico de texto con ▁▂▃▄▅▆▇█."""
    low, high = min(values), max(values)
    if high == low:
        return SPARK[3] * len(values)
    return "".join(SPARK[round((v - low) / (high - low) * 7)] for v in values)


def chart_line(group: GroupAnalysis, label: str) -> str:
    """Línea de texto del gráfico de 30 días de un grupo (o aviso claro si hay menos de 2 días)."""
    name = "%s · %s" % (label, CONDITION_TITLES[group.condition])
    points = group.chart
    if len(points) < 2:
        return "%s: histórico insuficiente (%d día con lectura verificada; se necesitan al menos 2 para dibujar la evolución)" % (name, len(points))
    values = [p for _, p in points]
    change = values[-1] - values[0]
    return "%s: %s mín %s · máx %s · %s → %s (%s, %s) · %d días" % (
        name, sparkline(values), eur(min(values)), eur(max(values)), eur(values[0]), eur(values[-1]), signed_eur(change),
        pct(change / values[0] * 100), len(values))


def svg_chart(groups: list[GroupAnalysis], label: str, today: str, width: int = 560, height: int = 190) -> str:
    """SVG inline (stdlib) con una línea por condición (nuevo/segunda mano) de una configuración. Sin datos suficientes: aviso."""
    drawable = [g for g in groups if len(g.chart) >= 2]
    if not drawable:
        days = max((len(g.chart) for g in groups), default=0)
        return '<p style="color:#57606a">Evolución 30 días: histórico insuficiente (%d día con lectura verificada; hacen falta al menos 2).</p>' % days
    start = dt.date.fromisoformat(today) - dt.timedelta(days=30)
    values = [p for g in drawable for _, p in g.chart]
    low, high = min(values), max(values)
    span = (high - low) or 1.0
    left, right, top, bottom = 56, 12, 14, 28

    def x_of(day: str) -> float:
        return left + (dt.date.fromisoformat(day) - start).days / 30 * (width - left - right)

    def y_of(price: float) -> float:
        return top + (1 - (price - low) / span) * (height - top - bottom)

    parts = ['<svg xmlns="http://www.w3.org/2000/svg" width="%d" height="%d" viewBox="0 0 %d %d" role="img" aria-label="%s">'
             % (width, height, width, height, html.escape("Evolución 30 días " + label)),
             '<rect width="100%%" height="100%%" fill="#ffffff" stroke="#d0d7de"/>']
    for price in (low, high):
        parts.append('<line x1="%d" x2="%d" y1="%.1f" y2="%.1f" stroke="#e1e4e8"/><text x="%d" y="%.1f" font-size="11" text-anchor="end" '
                     'fill="#57606a">%s</text>' % (left, width - right, y_of(price), y_of(price), left - 4, y_of(price) + 4, html.escape(eur(price))))
    parts.append('<text x="%d" y="%d" font-size="11" fill="#57606a">%s</text><text x="%d" y="%d" font-size="11" text-anchor="end" '
                 'fill="#57606a">%s</text>' % (left, height - 8, short_date(start.isoformat()), width - right, height - 8, short_date(today)))
    for index, group in enumerate(drawable):
        color = LINE_COLORS[group.condition]
        pts = " ".join("%.1f,%.1f" % (x_of(d), y_of(p)) for d, p in group.chart)
        parts.append('<polyline fill="none" stroke="%s" stroke-width="2" points="%s"/>' % (color, pts))
        parts.extend('<circle cx="%.1f" cy="%.1f" r="3" fill="%s"/>' % (x_of(d), y_of(p), color) for d, p in group.chart)
        parts.append('<text x="%d" y="%d" font-size="12" fill="%s">%s</text>' % (left + 8 + index * 130, top + 12, color,
                                                                                 html.escape(CONDITION_TITLES[group.condition])))
    parts.append("</svg>")
    return "".join(parts)


def chart_png(groups: list[GroupAnalysis], today: str) -> Optional[bytes]:
    """El mismo gráfico que svg_chart pero en PNG (para el correo). None si no hay al menos 2 días de histórico."""
    drawable = [g for g in groups if len(g.chart) >= 2]
    if not drawable:
        return None
    last = dt.date.fromisoformat(today)
    series = [(LINE_COLORS[g.condition], [(dt.date.fromisoformat(d).toordinal(), p) for d, p in g.chart]) for g in drawable]
    return render_line_chart_png(series, (last - dt.timedelta(days=30)).toordinal(), last.toordinal())


def _email_chart_html(groups: list[GroupAnalysis], label: str, today: str, cid: str, images: dict[str, bytes]) -> str:
    """Bloque HTML de un gráfico en el correo: <img cid> + leyenda de colores y rango (el PNG no lleva texto)."""
    png = chart_png(groups, today)
    if png is None:
        return svg_chart(groups, label, today)                  # solo el aviso «histórico insuficiente»
    images[cid] = png
    drawable = [g for g in groups if len(g.chart) >= 2]
    values = [p for g in drawable for _, p in g.chart]
    legend = " &nbsp; ".join('<span style="color:%s">&#9632; %s</span>' % (LINE_COLORS[g.condition], h(CONDITION_TITLES[g.condition])) for g in drawable)
    start = dt.date.fromisoformat(today) - dt.timedelta(days=30)
    return ('<img src="cid:%s" width="560" height="190" alt="%s" style="display:block;border:0">'
            '<p style="font-size:12px;color:#57606a;margin:4px 0">%s &nbsp;·&nbsp; máx %s · mín %s &nbsp;·&nbsp; %s → %s</p>'
            % (cid, h("Evolución 30 días " + label), legend, h(eur(max(values))), h(eur(min(values))),
               h(short_date(start.isoformat())), h(short_date(today))))


# ---------------------------------------------------------------------- piezas comunes
def best_lines(analysis: Analysis, catalog: Catalog) -> list[tuple[str, GroupAnalysis]]:
    """(texto, grupo) con el mejor precio de cada configuración y condición."""
    out = []
    for group in analysis.groups:
        label = "%s · %s" % (spec_label(catalog, group.config_id), CONDITION_TITLES[group.condition])
        out.append((label, group))
    return out


def best_text(group: GroupAnalysis) -> str:
    """«1.299 € en MediaMarkt (−40 € vs 29/12)» o el aviso de que no hay lectura verificada hoy."""
    if group.best is None or group.best.price is None:
        return "sin lectura verificada hoy"
    text = "%s en %s" % (eur(group.best.price), group.best.obs.store)
    if group.best_delta_eur is not None and group.previous_best_price is not None:
        text += " (mejor precio %s vs %s: %s)" % ("anterior " + eur(group.previous_best_price), short_date(group.previous_best_date),
                                                  "sin cambios" if group.best_delta_eur == 0 else signed_eur(group.best_delta_eur))
    else:
        text += " (sin día anterior para comparar)"
    return text


def overall_text(analysis: Analysis) -> str:
    """Variación general frente al día anterior (media de las series comparables)."""
    if analysis.overall_pct is None:
        return "sin día anterior con lectura verificada: no hay variación que comparar todavía"
    c = analysis.counts
    return "media %s en las series comparables (%d bajaron, %d subieron, %d sin cambios; anterior: %s)" % (
        pct(analysis.overall_pct), c["bajo"], c["subio"], c["sin_cambios"], short_date(analysis.previous_run_date))


def products_consulted(analysis: Analysis) -> int:
    """Número de configuraciones distintas consultadas."""
    return len({g.config_id for g in analysis.groups})


def store_counts(analysis: Analysis) -> tuple[int, int]:
    """(tiendas que respondieron bien, tiendas consultadas)."""
    queried = analysis.stores_queried
    return sum(1 for s in queried if s.responded), len(queried)


def evolution_buckets(analysis: Analysis) -> list[tuple[str, list[SeriesAnalysis]]]:
    """Series agrupadas por tipo de evolución, en el orden del informe."""
    names = [(LABEL_DOWN, "Han bajado de precio"), (LABEL_UP, "Han subido de precio"), (LABEL_SAME, "Sin cambios"),
             (LABEL_NEW, "Nuevas ofertas"), (LABEL_GONE, "Desaparecidos"), (LABEL_NO_STOCK, "Sin stock")]
    all_series = [s for g in analysis.groups for s in g.series]
    return [(title, [s for s in all_series if s.label == label]) for label, title in names]


def warnings_for(analysis: Analysis) -> list[str]:
    """Avisos de calidad: precios anormales descartados como mejor precio e histórico escaso."""
    items = [("PRECIO ANORMAL no usado como mejor precio ni oportunidad: %s %s %s (%s)" % (
        s.obs.store, s.obs.variant, eur(s.obs.price_eur), s.obs.note[-120:])) for g in analysis.groups for s in g.series
        if s.label == LABEL_SUSPICIOUS]
    if analysis.history_days < 2:
        items.append("Histórico insuficiente (%d día con lectura verificada): variaciones y gráfico aparecerán cuando haya datos de al menos 2 días." % analysis.history_days)
    return items


def no_reading_rows(analysis: Analysis, run_obs: list[Observation]) -> list[tuple[StoreStatus, list[str]]]:
    """Tiendas sin lectura verificada hoy, con su motivo y enlaces (las «solo enlace» no llevan precio)."""
    rows = []
    for status in analysis.stores:
        if status.mode != STATUS_LINK_ONLY and status.responded:
            continue
        links = list(dict.fromkeys(o.url for o in run_obs if o.store == status.store and o.url and not o.has_verified_price))
        rows.append((status, links))
    return rows


# ---------------------------------------------------------------------- Markdown
def render_markdown(analysis: Analysis, catalog: Catalog, run_obs: list[Observation]) -> str:
    """Informe en Markdown sin tablas, cursivas ni guiones bajos de énfasis."""
    ok, queried = store_counts(analysis)
    lines = ["# Precios MacBook · %s" % short_date(analysis.run_date), SEPARATOR, "## A) Resumen general",
             "• **Fecha del informe:** %s (hora de Bélgica)" % short_date(analysis.run_date),
             "• **Configuraciones consultadas:** %d" % products_consulted(analysis),
             "• **Tiendas que respondieron bien:** %d de %d consultadas" % (ok, queried)]
    for label, group in best_lines(analysis, catalog):
        lines.append("• **Mejor precio · %s:** %s" % (md_text(label), best_text(group)))
    lines.append("• **Variación general frente al día anterior:** " + overall_text(analysis))
    lines += ["⚠️ " + md_text(w) for w in warnings_for(analysis)]
    lines += [SEPARATOR, "## B) Comparativa por configuración"] + _md_comparison(analysis, catalog)
    lines += [SEPARATOR, "## C) Evolución de precios"] + _md_evolution(analysis, catalog)
    lines += [SEPARATOR, "## D) Mejores oportunidades"] + _md_opportunities(analysis, catalog)
    lines += [SEPARATOR, "## E) Evolución 30 días"] + ["• " + md_text(chart_line(g, spec_label(catalog, g.config_id))) for g in analysis.groups]
    lines += [SEPARATOR, "## F) Tiendas sin lectura hoy"] + _md_no_reading(analysis, run_obs)
    return "\n".join(lines) + "\n"


def _md_comparison(analysis: Analysis, catalog: Catalog) -> list[str]:
    """Una lista de una línea por tienda, de menor a mayor precio, separando nuevos y segunda mano."""
    lines: list[str] = []
    for condition in (CONDITION_NEW, CONDITION_USED):
        lines.append("### %s" % CONDITION_TITLES[condition])
        groups = analysis.groups_for(condition)
        if not groups:
            lines.append("• Sin lecturas")
        for group in groups:
            label = spec_label(catalog, group.config_id)
            lines.append("**%s**" % md_text(label))
            rows = group.priced()
            lines += ["• **%s** · %s · **%s** · %s [ficha](%s)" % (md_text(s.obs.store), md_text(product_text(s, label)), eur(s.price),
                                                                  variation_text(s), s.obs.url) for s in rows] or ["• Sin precio verificado hoy"]
    return lines


def _md_evolution(analysis: Analysis, catalog: Catalog) -> list[str]:
    """Bajaron / subieron / sin cambios / nuevas ofertas / desaparecidos."""
    lines: list[str] = []
    for title, items in evolution_buckets(analysis):
        lines.append("**%s (%d)**" % (title, len(items)))
        for s in items:
            cond = CONDITION_TITLES[s.obs.condition]
            price = eur(s.price) if s.price is not None else "—"
            lines.append("• %s · %s · %s · %s · %s" % (md_text(_store_variant(s)), md_text(spec_label(catalog, s.obs.config_id)), cond, price,
                                                       variation_text(s) if s.label not in (LABEL_GONE, LABEL_NO_STOCK) else md_text(s.reason)))
    return lines


def _opportunity_sentence(opp: Opportunity) -> str:
    """Ahorro de una oportunidad en una frase."""
    parts = []
    if opp.saving_vs_previous > 0:
        parts.append("ahorras %s (%s) frente al precio anterior (%s)" % (eur(opp.saving_vs_previous), pct(-opp.saving_vs_previous_pct).lstrip("+"),
                                                                       eur(opp.series.previous_price)))
    if opp.saving_vs_avg30 > 0:
        parts.append("%s por debajo de la media de 30 días" % eur(opp.saving_vs_avg30))
    return "; ".join(parts)


def _md_opportunities(analysis: Analysis, catalog: Catalog) -> list[str]:
    """Oportunidades separadas por condición."""
    lines: list[str] = []
    for condition in (CONDITION_NEW, CONDITION_USED):
        lines.append("### %s" % CONDITION_TITLES[condition])
        found = [o for g in analysis.groups_for(condition) for o in g.opportunities]
        found.sort(key=lambda o: o.best_saving, reverse=True)
        if not found:
            lines.append("• Sin oportunidades verificadas todavía (hace falta histórico con bajadas de precio)")
        for opp in found[:5]:
            s = opp.series
            lines.append("• **%s** %s · %s · **%s** · %s [ver ficha](%s)" % (md_text(s.obs.store), md_text(s.obs.variant), md_text(spec_label(catalog, s.obs.config_id)),
                                                                             eur(s.price), _opportunity_sentence(opp), s.obs.url))
    return lines


def _md_no_reading(analysis: Analysis, run_obs: list[Observation]) -> list[str]:
    """Tiendas sin lectura, con motivo y enlaces."""
    lines = []
    for status, links in no_reading_rows(analysis, run_obs):
        shown = " ".join("[enlace %d](%s)" % (i + 1, u) for i, u in enumerate(links[:8]))
        lines.append("• **%s** · %s %s" % (md_text(status.store), md_text(status.reason), shown))
    return lines or ["• Todas las tiendas consultadas respondieron"]


# ---------------------------------------------------------------------- HTML
def h(text: object) -> str:
    """Escapa texto para HTML."""
    return html.escape(str(text))


def _html_table(headers: list[str], rows: list[list[str]]) -> str:
    """Tabla HTML con estilos en línea (los clientes de correo ignoran las hojas de estilo externas)."""
    head = "".join('<th style="%s">%s</th>' % (CSS_HEAD, hd) for hd in headers)
    body = "".join("<tr>%s</tr>" % "".join('<td style="%s">%s</td>' % (CSS_CELL, cell) for cell in row) for row in rows)
    return '<table style="%s"><tr>%s</tr>%s</table>' % (CSS_TABLE, head, body)


def _html_comparison(analysis: Analysis, catalog: Catalog) -> str:
    """Tablas Tienda | Producto | Precio actual | Variación diaria, por configuración y condición."""
    out = []
    for condition in (CONDITION_NEW, CONDITION_USED):
        out.append("<h3>%s</h3>" % CONDITION_TITLES[condition])
        for group in analysis.groups_for(condition):
            label = spec_label(catalog, group.config_id)
            rows = [[h(s.obs.store), '<a href="%s">%s</a>' % (h(s.obs.url), h(product_text(s, label))), "<b>%s</b>" % h(eur(s.price)),
                     h(variation_text(s))] for s in group.priced()]
            out.append("<h4>%s</h4>" % h(label))
            out.append(_html_table(["Tienda", "Producto", "Precio actual", "Variación diaria"], rows) if rows else "<p>Sin precio verificado hoy.</p>")
    return "".join(out)


def _html_evolution(analysis: Analysis, catalog: Catalog) -> str:
    """Listas de evolución (bajaron, subieron, sin cambios, nuevas, desaparecidos/sin stock)."""
    out = []
    for title, items in evolution_buckets(analysis):
        out.append("<h4>%s (%d)</h4>" % (h(title), len(items)))
        if items:
            out.append("<ul>%s</ul>" % "".join("<li>%s · %s · %s · %s · %s</li>" % (
                h(_store_variant(s)), h(spec_label(catalog, s.obs.config_id)), h(CONDITION_TITLES[s.obs.condition]),
                h(eur(s.price) if s.price is not None else "—"),
                h(variation_text(s) if s.label not in (LABEL_GONE, LABEL_NO_STOCK) else s.reason)) for s in items))
    return "".join(out)


def _html_opportunities(analysis: Analysis, catalog: Catalog) -> str:
    """Oportunidades por condición, con enlace a la ficha."""
    out = []
    for condition in (CONDITION_NEW, CONDITION_USED):
        out.append("<h3>%s</h3>" % CONDITION_TITLES[condition])
        found = sorted((o for g in analysis.groups_for(condition) for o in g.opportunities), key=lambda o: o.best_saving, reverse=True)
        if not found:
            out.append("<p>Sin oportunidades verificadas todavía (hace falta histórico con bajadas de precio).</p>")
            continue
        rows = [[h(o.series.obs.store + (" " + o.series.obs.variant if o.series.obs.variant else "")), h(spec_label(catalog, o.series.obs.config_id)),
                 "<b>%s</b>" % h(eur(o.series.price)), h(_opportunity_sentence(o)), '<a href="%s">ficha</a>' % h(o.series.obs.url)] for o in found[:5]]
        out.append(_html_table(["Tienda", "Producto", "Precio", "Ahorro", "Enlace"], rows))
    return "".join(out)


def _html_no_reading(analysis: Analysis, run_obs: list[Observation]) -> str:
    """Tabla de tiendas sin lectura hoy."""
    rows = []
    for status, links in no_reading_rows(analysis, run_obs):
        shown = " ".join('<a href="%s">enlace %d</a>' % (h(u), i + 1) for i, u in enumerate(links[:8]))
        rows.append([h(status.store), h(status.reason), shown])
    return _html_table(["Tienda", "Motivo", "Enlaces"], rows) if rows else "<p>Todas las tiendas consultadas respondieron.</p>"


def render_html(analysis: Analysis, catalog: Catalog, run_obs: list[Observation], images: Optional[dict[str, bytes]] = None) -> str:
    """Informe en HTML con tablas. Gráficos SVG en línea; si se pasa `images`, PNG por cid (correo) y se rellena ese diccionario."""
    ok, queried = store_counts(analysis)
    summary = "".join("<li><b>Mejor precio · %s:</b> %s</li>" % (h(label), h(best_text(g))) for label, g in best_lines(analysis, catalog))
    warn = "".join('<p style="color:#9a3412">⚠️ %s</p>' % h(w) for w in warnings_for(analysis))
    def chart_block(cid: str) -> str:
        groups, label = [g for g in analysis.groups if g.config_id == cid], spec_label(catalog, cid)
        if images is None:
            return svg_chart(groups, label, analysis.run_date)
        return _email_chart_html(groups, label, analysis.run_date, "chart-" + cid, images)

    charts = "".join("<h4>%s</h4>%s<p style=\"color:#57606a\">%s</p>" % (
        h(spec_label(catalog, cid)), chart_block(cid),
        h("; ".join(chart_line(g, spec_label(catalog, cid)) for g in analysis.groups if g.config_id == cid and len(g.chart) >= 2)))
        for cid in dict.fromkeys(g.config_id for g in analysis.groups))
    return ('<html><body style="font-family:Arial,Helvetica,sans-serif;color:#1f2328;max-width:760px"><h2>Precios MacBook · %s</h2>'
            "<h3>A) Resumen general</h3><ul><li><b>Fecha del informe:</b> %s (hora de Bélgica)</li><li><b>Configuraciones consultadas:</b> %d</li>"
            "<li><b>Tiendas que respondieron bien:</b> %d de %d consultadas</li>%s<li><b>Variación general frente al día anterior:</b> %s</li></ul>%s"
            "<h3>B) Comparativa por configuración</h3>%s<h3>C) Evolución de precios</h3>%s<h3>D) Mejores oportunidades</h3>%s"
            "<h3>E) Evolución 30 días</h3>%s<h3>F) Tiendas sin lectura hoy</h3>%s"
            '<p style="color:#57606a;font-size:12px">Solo se muestran como precio actual lecturas verificadas en esta ejecución. '
            "Uso personal y no comercial.</p></body></html>") % (
        h(short_date(analysis.run_date)), h(short_date(analysis.run_date)), products_consulted(analysis), ok, queried, summary,
        h(overall_text(analysis)), warn, _html_comparison(analysis, catalog), _html_evolution(analysis, catalog),
        _html_opportunities(analysis, catalog), charts, _html_no_reading(analysis, run_obs))


def build_report(analysis: Analysis, catalog: Catalog, run_obs: list[Observation]) -> Report:
    """Genera el informe completo (asunto, HTML y Markdown) a partir del mismo análisis."""
    bests = ["%s %s" % (spec_label(catalog, g.config_id).split(" · ")[0].replace("MacBook ", ""), eur(g.best.price))
             for g in analysis.groups if g.condition == CONDITION_NEW and g.best and g.best.price is not None]
    subject = "Precios MacBook %s%s" % (short_date(analysis.run_date), (" · mejor nuevo: " + "; ".join(bests)) if bests else " · sin lecturas nuevas verificadas")
    images: dict[str, bytes] = {}
    html_email = render_html(analysis, catalog, run_obs, images)
    return Report(subject, render_html(analysis, catalog, run_obs), render_markdown(analysis, catalog, run_obs), analysis.run_date,
                  html_email, images)
