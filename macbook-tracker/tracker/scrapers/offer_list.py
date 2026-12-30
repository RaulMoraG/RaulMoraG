"""Scraper base para páginas con listas de ofertas en JSON-LD (variantes, ItemList): MediaMarkt, Krefel."""
from __future__ import annotations

from typing import Optional

from tracker.models import Observation, ProductSpec, STATUS_NOT_FOUND
from tracker.parsing import OfferRecord, json_ld_objects, keyboard_layout, offer_records
from tracker.products import matches_spec
from tracker.scrapers.base import ScrapeContext, Scraper, ok_status


class OfferListScraper(Scraper):
    """Lee ofertas de las páginas semilla, elige la AZERTY más barata de la configuración y la contrasta."""

    site_root = ""
    evidence = "ld+json de la página (variante más barata AZERTY)"
    accepted_layouts = ("qwerty",)  # teclados rechazados
    require_azerty = True

    def candidates(self, records: list[OfferRecord], spec: ProductSpec) -> list[OfferRecord]:
        """Ofertas con precio, URL y configuración exacta; solo AZERTY."""
        return [r for r in records if r.price and r.url and (not self.require_azerty or "azerty" in r.name.lower())
                and matches_spec(r.name, spec, self.condition, self.accepted_layouts)]

    def cross_check(self, ctx: ScrapeContext, spec: ProductSpec, record: OfferRecord) -> tuple[bool, str, str]:
        """(verificado, disponibilidad, evidencia). Por defecto no hay contraste adicional."""
        return True, record.availability, self.evidence

    def row_for(self, ctx: ScrapeContext, spec: ProductSpec, page_url: str, options: list[OfferRecord]) -> Observation:
        """Observación de la oferta más barata, con las demás variantes en la nota."""
        best = min(options, key=lambda r: r.price or 0)
        verified, availability, evidence = self.cross_check(ctx, spec, best)
        others = "; ".join("%s=%s" % (" / ".join(r.name.split(" - ")[-2:]), r.price) for r in options if r.price != best.price)[:300]
        return self.observation(
            spec, url=best.url, title=best.name, price_eur=best.price, availability=availability if verified else "unknown",
            query_status=ok_status(verified), verified=verified, variant=keyboard_layout(best.name), evidence=evidence,
            note=("otras variantes AZERTY: " + others if others else "") + ("" if verified else " | AUTOCHEQUEO FALLA"))

    def scrape_spec(self, ctx: ScrapeContext, spec: ProductSpec) -> list[Observation]:
        """Recorre las semillas hasta encontrar ofertas de la configuración."""
        last: Optional[Observation] = None
        urls = self.config.seed_urls(spec.config_id, "products") + self.config.seed_urls(spec.config_id, "listings")
        for url in urls:
            response = self.get(ctx, url)
            if not response.ok:
                last = self.failure(spec, url, response)
                continue
            options = self.candidates(offer_records(json_ld_objects(response.body), self.site_root), spec)
            if options:
                return [self.row_for(ctx, spec, url, options)]
            last = self.observation(spec, url=url, query_status=STATUS_NOT_FOUND, note="sin variante AZERTY de esta configuración en la página")
        return [last] if last else [self.observation(spec, note="sin URL semilla")]
