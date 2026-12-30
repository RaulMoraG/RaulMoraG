"""Cash Converters BE (SEGUNDA MANO): categoría de portátiles + fichas. Su buscador interno está PROHIBIDO por robots.txt.

La lista incluye artículos agotados: el stock real se lee en la ficha (JSON-LD offers.availability).
"""
from __future__ import annotations

import html
import re
from dataclasses import dataclass
from typing import Optional

from tracker.models import (AVAIL_IN_STOCK, CONDITION_USED, Observation, ProductSpec, STATUS_NOT_FOUND)
from tracker.net.http import Response
from tracker.parsing import availability_code, clean_spaces, find_json_ld_product, first_offer, json_ld_objects, parse_number
from tracker.products import MATCH_NONE, match_level, matches_spec, normalize_text, parse_title
from tracker.scrapers.base import ScrapeContext, Scraper

_CARD_RE = re.compile(r'<article class="product-miniature.*?</article>', re.S)
_LINK_RE = re.compile(r'href="([^"]+/(\d+)-([^"]+)\.html)"')
_PRICE_RE = re.compile(r'class="price"[^>]*>\s*([\d\s.,\xa0]+)\s*€')
_CITY_RE = re.compile(r"storefront</i>\s*([^<]+)<")
_CYCLES_RE = re.compile(r"(\d+) ?cycles?")


@dataclass
class Card:
    """Tarjeta de la lista de categoría."""

    item_id: str
    url: str
    slug: str
    price: Optional[float]
    city: str


def parse_cards(body: str) -> list[Card]:
    """Tarjetas <article class="product-miniature"> de una página de categoría."""
    cards = []
    for article in _CARD_RE.findall(body):
        link = _LINK_RE.search(article)
        if not link:
            continue
        price, city = _PRICE_RE.search(article), _CITY_RE.search(article)
        cards.append(Card(link.group(2), link.group(1), link.group(3), parse_number(price.group(1).replace("\xa0", "").replace(" ", "")) if price else None,
                          html.unescape(city.group(1)).strip().title() if city else ""))
    return cards


class CashConvertersScraper(Scraper):
    """Segunda mano: sus precios llevan condition='segunda_mano' y nunca se mezclan con los nuevos."""

    condition = CONDITION_USED
    seed_kinds = ("listings",)

    def target_specs(self, ctx: ScrapeContext) -> list[ProductSpec]:
        """Todas las configuraciones consultadas: la categoría es común a todas."""
        return list(ctx.specs) if self.config.options.get("category_url") else []

    def crawl_category(self, ctx: ScrapeContext) -> tuple[dict[str, Card], Optional[Response], int]:
        """Recorre las páginas de la categoría hasta que no aparezcan tarjetas nuevas."""
        base = str(self.config.options["category_url"])
        cards: dict[str, Card] = {}
        last: Optional[Response] = None
        pages = 0
        for page in range(1, int(self.config.options.get("max_pages", 90)) + 1):
            last = self.get(ctx, base if page == 1 else "%s?page=%d" % (base, page))
            pages = page
            if not last.ok:
                break
            fresh = [c for c in parse_cards(last.body) if c.item_id not in cards]
            cards.update({c.item_id: c for c in fresh})
            if not fresh:
                break
        return cards, last, pages

    def run(self, ctx: ScrapeContext) -> list[Observation]:
        """Rastrea la categoría una vez y busca candidatas para cada configuración."""
        specs = self.target_specs(ctx)
        if not specs:
            return []
        cards, last, pages = self.crawl_category(ctx)
        base = str(self.config.options["category_url"])
        if not cards:
            response = last or Response(0, "", "sin lectura", STATUS_NOT_FOUND)
            return [self.failure(s, base, response) for s in specs]
        rows: list[Observation] = []
        for spec in specs:
            try:
                rows.extend(self.rows_for_spec(ctx, spec, list(cards.values()), pages))
            except Exception as exc:
                rows.append(self.observation(spec, url=base, query_status="error", note="excepción: %r" % exc))
        return rows

    def scrape_spec(self, ctx: ScrapeContext, spec: ProductSpec) -> list[Observation]:  # pragma: no cover - run() lo cubre
        """No se usa: la categoría se rastrea una sola vez en run()."""
        return self.run(ScrapeContext(ctx.http, [spec], ctx.env))

    def candidate_cards(self, cards: list[Card], spec: ProductSpec) -> list[Card]:
        """Tarjetas cuyo texto de URL no contradice la configuración (chip exacto, sin Intel/accesorios)."""
        found = [c for c in cards if matches_spec(c.slug, spec, self.condition, (), allow_partial=True)]
        return sorted(found, key=lambda c: c.price or 9e9)

    def rows_for_spec(self, ctx: ScrapeContext, spec: ProductSpec, cards: list[Card], pages: int) -> list[Observation]:
        """Fichas de las candidatas más baratas; solo las EN STOCK y con configuración confirmada."""
        base = str(self.config.options["category_url"])
        keep, max_sheets = int(self.config.options.get("keep", 5)), int(self.config.options.get("max_sheets", 25))
        candidates = self.candidate_cards(cards, spec)
        rows: list[Observation] = []
        for card in candidates[:max_sheets]:
            row = self.read_sheet(ctx, spec, card)
            if row is not None:
                rows.append(row)
            if len([r for r in rows if r.verified]) >= keep:
                break
        rows.sort(key=lambda r: r.price_eur or 9e9)
        return rows[:keep] or [self.observation(
            spec, url=base, note="0 artículos InStock de esta config (candidatas por nombre: %d; páginas leídas de la categoría: %d)" % (len(candidates), pages))]

    def read_sheet(self, ctx: ScrapeContext, spec: ProductSpec, card: Card) -> Optional[Observation]:
        """Ficha de un artículo: None si no se lee, está agotado o contradice la configuración."""
        response = self.get(ctx, card.url)
        if not response.ok:
            return None
        product = find_json_ld_product(json_ld_objects(response.body), with_offers=False)
        offer = first_offer(product.get("offers")) if product else {}
        availability = availability_code(offer.get("availability")) if offer else ("OutOfStock" if "rupture de stock" in response.body.lower() else "unknown")
        if availability != AVAIL_IN_STOCK or not product:
            return None
        text = html.unescape("%s %s" % (product.get("name", ""), product.get("description", "")))
        level = match_level(parse_title(text), spec)
        if level == MATCH_NONE or parse_title(text).excluded:
            return None  # la ficha contradice la configuración buscada: se descarta
        parsed = parse_title(text)
        confirmed = parsed.ram_gb == spec.ram_gb and parsed.storage_gb == spec.storage_gb  # como v2: RAM y disco deben constar
        layout = "QWERTY" if "qwerty" in normalize_text(text + card.url) else ""
        cycles = _CYCLES_RE.search(normalize_text(text + " " + card.url))
        note = "tienda %s; %s; %sgarantía 1 año; reserva 24 h; pago Cash/Bancontact/Eco-cheques%s" % (
            card.city, ("%s ciclos de batería" % cycles.group(1)) if cycles else "ciclos de batería no constan",
            "teclado QWERTY; " if layout else "", "" if confirmed else " | config sin confirmar en la ficha (RAM/disco no constan)")
        if confirmed and parsed.screen_in is None:
            note += "; tamaño de pantalla no consta en la ficha"
        return self.observation(
            spec, url=card.url, variant="%s #%s" % (card.city, card.item_id), title=clean_spaces(str(product.get("name", ""))),
            price_eur=parse_number(offer.get("price")), currency=str(offer.get("priceCurrency") or "EUR"), availability=availability,
            query_status="ok" if confirmed else STATUS_NOT_FOUND, verified=confirmed,
            evidence="ficha ld+json Product.offers.price + offers.availability=InStock", note=note)
