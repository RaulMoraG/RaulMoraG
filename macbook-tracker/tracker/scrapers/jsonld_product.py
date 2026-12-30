"""Lector genérico de fichas con JSON-LD Product y scraper base «semillas + listado» (Coolblue, Vanden Borre).

Cada tienda solo aporta: la expresión de enlaces de producto, un filtro de URL y, si quiere, un autochequeo.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Callable, Optional
from urllib.parse import urljoin

from tracker.models import Observation, ProductSpec, STATUS_NOT_FOUND
from tracker.parsing import (availability_code, first_offer, json_ld_objects, keyboard_layout, parse_number)
from tracker.products import matches_spec
from tracker.scrapers.base import ScrapeContext, Scraper, ok_status


@dataclass
class ProductPage:
    """Ficha de producto leída de JSON-LD."""

    name: str
    price: Optional[float]
    currency: str
    availability: str
    old_price: Optional[float]


def read_product_page(body: str, accept_name: Optional[Callable[[str], bool]] = None) -> Optional[ProductPage]:
    """Primer Product con oferta (y nombre aceptado) del JSON-LD de la página."""
    for obj in json_ld_objects(body):
        offer = first_offer(obj.get("offers"))
        if obj.get("@type") != "Product" or not offer:
            continue
        name = str(obj.get("name", ""))
        if accept_name and not accept_name(name):
            continue
        old = [parse_number(s.get("price")) for s in offer.get("priceSpecification", [])
               if isinstance(s, dict) and "Strikethrough" in str(s.get("priceType"))]
        return ProductPage(name, parse_number(offer.get("price")), str(offer.get("priceCurrency") or "EUR"),
                           availability_code(offer.get("availability")), old[0] if old else None)
    return None


class ListingProductScraper(Scraper):
    """Fichas semilla + enlaces descubiertos en listados, con autochequeo opcional por tienda."""

    link_pattern: "re.Pattern[str]" = re.compile(r"$^")
    max_rows = 5
    stop_at_first = False
    evidence = "ld+json Product.offers.price"

    def accept_link(self, url: str, spec: ProductSpec) -> bool:
        """¿El enlace descubierto parece de esta configuración? (por el texto de la URL)"""
        slug = url.rsplit("/", 1)[-1].rsplit(".", 1)[0]
        return matches_spec(slug, spec, self.condition)

    def normalize_link(self, link: str, base: str) -> str:
        """URL absoluta de un enlace encontrado en el HTML."""
        return urljoin(base, link)

    def verify(self, page: ProductPage, body: str, spec: ProductSpec) -> tuple[bool, str]:
        """Autochequeo extra (precio visible, etc.). Por defecto solo exige que el nombre coincida con la configuración."""
        return matches_spec(page.name, spec, self.condition), ""

    def discover(self, ctx: ScrapeContext, spec: ProductSpec) -> tuple[list[str], Optional[Observation]]:
        """URLs de fichas (semillas + enlaces filtrados de los listados) y, si un listado falló, su observación de fallo."""
        urls = self.config.seed_urls(spec.config_id, "products")
        known = {u.rsplit("/", 1)[-1] for u in urls}
        failed: Optional[Observation] = None
        for listing in self.config.seed_urls(spec.config_id, "listings"):
            response = self.get(ctx, listing)
            if not response.ok:
                failed = self.failure(spec, listing, response)
                continue
            for link in dict.fromkeys(self.link_pattern.findall(response.body)):
                absolute = self.normalize_link(link, listing)
                if self.accept_link(absolute, spec) and absolute.rsplit("/", 1)[-1] not in known:
                    urls.append(absolute)
                    known.add(absolute.rsplit("/", 1)[-1])
        return urls[: max(self.max_rows, len(self.config.seed_urls(spec.config_id, "products")))], failed

    def read_row(self, ctx: ScrapeContext, spec: ProductSpec, url: str) -> Observation:
        """Lee una ficha y construye su observación (verificada solo si pasa el autochequeo)."""
        response = self.get(ctx, url)
        if not response.ok:
            return self.failure(spec, url, response)
        page = read_product_page(response.body)
        if page is None:
            return self.observation(spec, url=url, note="sin JSON-LD Product")
        verified, problem = self.verify(page, response.body, spec)
        verified = bool(verified and page.price is not None)
        old = "precio anterior tachado %s EUR; " % page.old_price if page.old_price else ""
        return self.observation(
            spec, url=url, title=page.name, price_eur=page.price, currency=page.currency, availability=page.availability,
            query_status=ok_status(verified), verified=verified, variant=keyboard_layout(page.name),
            evidence=self.evidence, note=old + ("" if verified else "AUTOCHEQUEO FALLA: %s" % (problem or "config o precio no coinciden")))

    def scrape_spec(self, ctx: ScrapeContext, spec: ProductSpec) -> list[Observation]:
        """La mejor observación (la verificada más barata) entre las fichas revisadas."""
        urls, failed = self.discover(ctx, spec)
        rows: list[Observation] = []
        for url in urls:
            rows.append(self.read_row(ctx, spec, url))
            if self.stop_at_first and rows[-1].verified:
                break
        if not rows:
            return [failed or self.observation(spec, query_status=STATUS_NOT_FOUND, note="sin fichas candidatas")]
        best = self.best_verified(rows)
        if best is None:
            best = failed if failed and all(r.query_status != "ok" for r in rows) and all(r.price_eur is None for r in rows) else rows[0]
        if best.price_eur is not None:
            best.note += " | variantes revisadas: " + "; ".join("%s=%s" % (r.title[-30:], r.price_eur) for r in rows)
        return [best]
