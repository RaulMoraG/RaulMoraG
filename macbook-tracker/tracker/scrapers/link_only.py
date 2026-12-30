"""Solo enlaces (Amazon.fr, Bol.com): CERO peticiones. Decisión del usuario; ver NOTAS_CONDICIONES.md."""
from __future__ import annotations

import re

from tracker.config import MODE_LINK_ONLY
from tracker.models import Observation, ProductSpec, STATUS_LINK_ONLY
from tracker.scrapers.base import ScrapeContext, Scraper

_ASIN_RE = re.compile(r"/dp/([A-Z0-9]{10})")


class LinkOnlyScraper(Scraper):
    """Devuelve un enlace por URL semilla, sin precio y sin tocar la red."""

    mode = MODE_LINK_ONLY
    seed_kinds = ("links",)

    def scrape_spec(self, ctx: ScrapeContext, spec: ProductSpec) -> list[Observation]:
        """Una observación link_only por enlace (variante = ASIN en Amazon)."""
        rows = []
        for url in self.config.seed_urls(spec.config_id, "links"):
            asin = _ASIN_RE.search(url)
            rows.append(self.observation(spec, url=url, variant=asin.group(1) if asin else "", query_status=STATUS_LINK_ONLY,
                                          note="Solo enlace (decisión del usuario): no se automatizan ni búsquedas ni fichas"))
        return rows
