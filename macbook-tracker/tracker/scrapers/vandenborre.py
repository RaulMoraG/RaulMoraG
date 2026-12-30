"""Vanden Borre: conector LISTO pero PENDIENTE (robots.txt no legible desde el entorno actual: no se pide nada)."""
from __future__ import annotations

import re

from tracker.scrapers.jsonld_product import ListingProductScraper


class VandenBorreScraper(ListingProductScraper):
    """Fichas JSON-LD de vandenborre.be; se detiene en la primera ficha verificada."""

    link_pattern = re.compile(r'href="((?:https://www\.vandenborre\.be)?/apple-macbook/[a-z0-9-]+)"')
    stop_at_first = True
    evidence = "ld+json Product.offers.price (Product cuyo name coincide con la config)"
