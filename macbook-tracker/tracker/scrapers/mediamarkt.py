"""MediaMarkt.be: JSON-LD hasVariant/ItemList; la variante más barata se contrasta con su propia ficha."""
from __future__ import annotations

from tracker.parsing import OfferRecord, first_offer, json_ld_objects, parse_number
from tracker.products import matches_spec
from tracker.models import ProductSpec
from tracker.scrapers.base import ScrapeContext
from tracker.scrapers.offer_list import OfferListScraper


class MediaMarktScraper(OfferListScraper):
    """Conector de MediaMarkt: AZERTY más barata = precio de su propia ficha (BuyAction)."""

    site_root = "https://www.mediamarkt.be"
    evidence = "ld+json hasVariant[].offers.price (variante AZERTY más barata) = ld+json de su propia ficha"

    def cross_check(self, ctx: ScrapeContext, spec: ProductSpec, record: OfferRecord) -> tuple[bool, str, str]:
        """Contraste: precio y configuración de la ficha propia de la variante."""
        response = self.get(ctx, record.url)
        if not response.ok:
            return False, record.availability, self.evidence + " (ficha propia no legible)"
        own = next((o for o in json_ld_objects(response.body) if o.get("@type") == "BuyAction"), {}).get("object", {})
        own_price = parse_number(first_offer(own.get("offers")).get("price")) if own else None
        verified = own_price == record.price and matches_spec(str(own.get("name", "")), spec, self.condition)
        return verified, record.availability, "%s (ficha propia: %s)" % (self.evidence, own_price)
