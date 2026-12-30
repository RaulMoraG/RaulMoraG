"""Krefel: conector LISTO pero PENDIENTE (CDN en HTTP 500 y robots.txt ilegible desde este entorno: no se pide nada).

Cuando haya HTML real validado se afinarán los selectores; hoy solo lee JSON-LD schema.org (ItemList/Product).
"""
from __future__ import annotations

from tracker.scrapers.offer_list import OfferListScraper


class KrefelScraper(OfferListScraper):
    """Lista de búsqueda de krefel.be leída por JSON-LD, sin suponer otra estructura."""

    site_root = "https://www.krefel.be"
    require_azerty = False
    evidence = "ld+json ItemList de la página de búsqueda"
