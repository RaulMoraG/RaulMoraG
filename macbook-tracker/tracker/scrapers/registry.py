"""Registro de scrapers: de la clave `implementation` de stores.toml a la clase."""
from __future__ import annotations

from typing import Iterable, Optional

from tracker.config import AppConfig, StoreConfig
from tracker.scrapers.apple import AppleScraper
from tracker.scrapers.base import Scraper
from tracker.scrapers.cashconverters import CashConvertersScraper
from tracker.scrapers.coolblue import CoolblueScraper
from tracker.scrapers.krefel import KrefelScraper
from tracker.scrapers.link_only import LinkOnlyScraper
from tracker.scrapers.mediamarkt import MediaMarktScraper
from tracker.scrapers.official_feed import OfficialFeedScraper
from tracker.scrapers.vandenborre import VandenBorreScraper

SCRAPER_CLASSES: dict[str, type[Scraper]] = {
    "apple": AppleScraper, "coolblue": CoolblueScraper, "mediamarkt": MediaMarktScraper,
    "cashconverters": CashConvertersScraper, "vandenborre": VandenBorreScraper, "krefel": KrefelScraper,
    "official_feed": OfficialFeedScraper, "link_only": LinkOnlyScraper,
}


def build_scrapers(config: AppConfig, only: Optional[Iterable[str]] = None) -> list[Scraper]:
    """Instancia los scrapers habilitados; `only` filtra por clave/nombre/alias de tienda."""
    wanted = {o.strip().lower() for o in only} if only else None
    scrapers: list[Scraper] = []
    for store in config.stores.values():
        if not store.enabled or (wanted is not None and not _selected(store, wanted)):
            continue
        scrapers.append(SCRAPER_CLASSES[store.implementation](store))
    return scrapers


def _selected(store: StoreConfig, wanted: set[str]) -> bool:
    """¿La tienda está en la lista --only?"""
    names = {store.key, store.name.lower(), *(a.lower() for a in store.aliases)}
    return bool(names & wanted)


def unknown_only(config: AppConfig, only: Iterable[str]) -> list[str]:
    """Nombres de --only que no corresponden a ninguna tienda (para avisar al usuario)."""
    return [o for o in only if config.store_by_name(o) is None]
