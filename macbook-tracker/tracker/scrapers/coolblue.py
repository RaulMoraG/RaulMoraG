"""Coolblue.be: ficha JSON-LD (precio actual) contrastada con el importe visible en el HTML."""
from __future__ import annotations

import re

from tracker.models import ProductSpec
from tracker.products import matches_spec
from tracker.scrapers.jsonld_product import ListingProductScraper, ProductPage

_VISIBLE_PRICE_RE = re.compile(r"(\d{1,3}(?:\.\d{3})*)(?:<!-- -->)?,-")


def visible_prices(body: str) -> set[int]:
    """Importes enteros mostrados en el HTML («1.339,-»)."""
    return {int(m.replace(".", "")) for m in _VISIBLE_PRICE_RE.findall(body)}


class CoolblueScraper(ListingProductScraper):
    """Conector de Coolblue: solo variantes AZERTY; el precio JSON-LD debe verse también en el HTML."""

    link_pattern = re.compile(r'href="(https://www\.coolblue\.be/(?:fr|en|nl)/(?:produit|product)/\d+/[^"]+)"')
    evidence = "ld+json Product.offers.price (precio actual); igual al importe visible en el HTML"

    def accept_link(self, url: str, spec: ProductSpec) -> bool:
        """Solo enlaces AZERTY cuyo texto describe exactamente la configuración."""
        slug = url.rsplit("/", 1)[-1][:-5]
        return "azerty" in url and matches_spec(slug, spec, self.condition)

    def verify(self, page: ProductPage, body: str, spec: ProductSpec) -> tuple[bool, str]:
        """Configuración del nombre exacta y precio JSON-LD presente en el HTML visible."""
        if not matches_spec(page.name, spec, self.condition):
            return False, "el nombre de la ficha no coincide con la configuración"
        if page.price is None or page.price not in visible_prices(body):
            return False, "el precio JSON-LD no coincide con el importe visible"
        return True, ""
