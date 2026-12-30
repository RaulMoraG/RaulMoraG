"""Fuente OFICIAL/autorizada (Fnac, Kieskeurig): feed CSV de afiliados o API. Sin acceso: solo enlace, sin peticiones."""
from __future__ import annotations

import csv
import datetime as dt
import io
import os
from typing import Optional

from tracker.config import MODE_OFFICIAL
from tracker.models import Observation, ProductSpec, STATUS_NOT_FOUND, STATUS_OK, STATUS_PENDING_OFFICIAL
from tracker.parsing import parse_number
from tracker.products import matches_spec
from tracker.scrapers.base import ScrapeContext, Scraper

NAME_COLUMNS = ("product_name", "name", "title", "nom")
PRICE_COLUMNS = ("search_price", "price", "prix")
LINK_COLUMNS = ("merchant_deep_link", "aw_deep_link", "url", "link")
STOCK_COLUMNS = ("in_stock", "availability", "stock")
IN_STOCK_WORDS = ("1", "true", "yes", "oui", "in stock", "en stock")


def pick(row: dict, columns: tuple[str, ...]) -> str:
    """Primer valor no vacío entre varias posibles columnas."""
    return next((row[c] for c in columns if c in row and row[c]), "")


def read_feed(path: str) -> list[dict]:
    """Lee un CSV/TSV de feed (detecta el separador)."""
    with open(path, encoding="utf-8-sig", newline="") as handle:
        text = handle.read()
    dialect = csv.Sniffer().sniff(text[:4000], delimiters=",;\t|")
    return list(csv.DictReader(io.StringIO(text), dialect=dialect))


class OfficialFeedScraper(Scraper):
    """Lee el feed indicado por la variable de entorno de la tienda; sin feed, devuelve «solo enlace/pendiente»."""

    mode = MODE_OFFICIAL
    seed_kinds = ("links",)

    def target_specs(self, ctx: ScrapeContext) -> list[ProductSpec]:
        """Todas las configuraciones: un feed cubre el catálogo completo."""
        return list(ctx.specs)

    def link_for(self, spec: ProductSpec) -> str:
        """Enlace a la tienda para esta configuración (semilla propia o enlace general)."""
        own = self.config.seed_urls(spec.config_id, "links")
        return own[0] if own else str(self.config.options.get("link", ""))

    def scrape_spec(self, ctx: ScrapeContext, spec: ProductSpec) -> list[Observation]:
        """Lee el feed si está disponible; si no, deja la tienda pendiente de fuente oficial."""
        env_name = str(self.config.options.get("env", ""))
        path = ctx.env.get(env_name, "")
        if not (path and os.path.exists(path)):
            return [self.observation(spec, url=self.link_for(spec), query_status=STATUS_PENDING_OFFICIAL,
                                     note="Conector preparado; falta acceso oficial/autorizado (feed de afiliados o API). Variable %s sin definir" % env_name)]
        return [self.row_from_feed(spec, read_feed(path), path)]

    def row_from_feed(self, spec: ProductSpec, rows: list[dict], path: str) -> Observation:
        """La fila de feed más barata que coincide EXACTAMENTE con la configuración."""
        options = [(parse_number(pick(r, PRICE_COLUMNS)), r) for r in rows
                   if matches_spec(pick(r, NAME_COLUMNS), spec, self.condition) and parse_number(pick(r, PRICE_COLUMNS))]
        if not options:
            return self.observation(spec, url=self.link_for(spec), query_status=STATUS_NOT_FOUND, note="feed oficial leído sin esta configuración")
        price, row = min(options, key=lambda o: o[0])  # type: ignore[arg-type,return-value]
        in_stock = pick(row, STOCK_COLUMNS).lower() in IN_STOCK_WORDS
        modified = dt.datetime.fromtimestamp(os.path.getmtime(path), dt.timezone.utc).strftime("%Y-%m-%d")
        return self.observation(
            spec, url=pick(row, LINK_COLUMNS) or self.link_for(spec), title=pick(row, NAME_COLUMNS), price_eur=price,
            availability="InStock" if in_stock else "unknown", query_status=STATUS_OK, verified=True,
            evidence="feed oficial %s (modificado %s)" % (os.path.basename(path), modified))
