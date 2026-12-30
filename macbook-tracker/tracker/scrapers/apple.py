"""Apple Store BE: lista de configuraciones comprables (<noscript>) + precios de PRODUCT_SELECTION_BOOTSTRAP + ficha."""
from __future__ import annotations

import json
import re
from typing import Optional
from urllib.parse import quote

from tracker.models import FAMILY_AIR, Observation, ProductSpec, STATUS_NOT_FOUND
from tracker.parsing import clean_spaces, find_json_ld_product, first_offer, json_ld_objects, parse_number
from tracker.products import matches_spec, normalize_text, parse_title
from tracker.scrapers.base import ScrapeContext, Scraper, ok_status

_ITEM_RE = re.compile(r'<div class="item">\s*<a href="([^"]+)"[^>]*>\s*<div class="details">(.*?)</div>', re.S)
_CORES_RE = re.compile(r"cpu (\d+) c.urs, gpu (\d+) c.urs")
_COLOUR_RE = re.compile(r"gpu \d+ c.urs, (?:([^,]+), )?(?:verre|\d+ go)", re.I)
_URL_SAFE = ":/%?&=~-._"


def apple_items(body: str) -> list[tuple[str, str]]:
    """Pares (URL de la configuración, texto descriptivo) de la lista <noscript> de la página."""
    return [(re.sub(r"\s+", "", url), clean_spaces(text)) for url, text in _ITEM_RE.findall(body)]


def bootstrap_prices(body: str) -> dict[str, float]:
    """Precios por clave de configuración leídos de productSelectionData.mainDisplayValues.prices."""
    start = body.find("productSelectionData:")
    if start < 0:
        return {}
    try:
        data, _ = json.JSONDecoder().raw_decode(body[start + 21:].lstrip())
        return {k: v["amount"] for k, v in data["mainDisplayValues"]["prices"].items() if isinstance(v, dict) and "amount" in v}
    except (ValueError, KeyError, TypeError):
        return {}


def bootstrap_key_pattern(spec: ProductSpec, cpu: str, gpu: str) -> str:
    """Expresión de la clave de precio: «13inch-<color>-<cpu>-<gpu>» (Air) o «14inch-<color>-standard-<chip>-<cpu>-<gpu>» (Pro)."""
    if spec.family == FAMILY_AIR:
        return r"^%dinch-[a-z]+-%s-%s$" % (spec.screen_in, cpu, gpu)
    return r"^%dinch-[a-z]+-standard-%s-%s-%s$" % (spec.screen_in, spec.chip, cpu, gpu)


def latest_chip(items: list[tuple[str, str]], family: str) -> Optional[str]:
    """Chip base más reciente que vende la tienda para esa familia (informativo)."""
    chips = [parse_title(text).chip for _, text in items if parse_title(text).family == family]
    base = [c for c in chips if c and re.fullmatch(r"m\d+", c)]
    return max(base, key=lambda c: int(c[1:])) if base else None


class AppleScraper(Scraper):
    """Conector de Apple: la configuración seguida se elige por el catálogo; el chip más reciente solo se anota."""

    seed_kinds = ("listings",)

    def candidates(self, items: list[tuple[str, str]], spec: ProductSpec) -> list[tuple[int, str, str, "re.Match[str]"]]:
        """Configuraciones comprables que coinciden EXACTAMENTE (sin nano-texturizado), ordenadas por GPU (la base primero)."""
        found = []
        for url, text in items:
            cores = _CORES_RE.search(normalize_text(text))
            if cores and matches_spec(text, spec, self.condition, ()):
                found.append((int(cores.group(2)), url, text, cores))
        return sorted(found, key=lambda c: (c[0], c[1]))

    def scrape_spec(self, ctx: ScrapeContext, spec: ProductSpec) -> list[Observation]:
        """Una configuración: lista de la página de compra -> candidata base -> ficha -> autochequeo contra el bootstrap."""
        page_url = self.config.seed_urls(spec.config_id, "listings")[0]
        response = self.get(ctx, page_url)
        if not response.ok:
            return [self.failure(spec, page_url, response)]
        items, prices = apple_items(response.body), bootstrap_prices(response.body)
        found = self.candidates(items, spec)
        newest = latest_chip(items, spec.family)
        if not found:
            return [self.observation(spec, url=page_url, query_status=STATUS_NOT_FOUND,
                                     note="no hay configuración %s en la página (chip más reciente en la tienda: %s)" % (spec.display_name, (newest or "?").upper()))]
        return [self.read_candidate(ctx, spec, found[0], prices, newest)]

    def read_candidate(self, ctx: ScrapeContext, spec: ProductSpec, candidate: tuple, prices: dict[str, float],
                       newest: Optional[str]) -> Observation:
        """Lee la ficha de la candidata y verifica su precio contra el bootstrap de la página principal."""
        _, raw_url, text, cores = candidate
        url = quote(raw_url, safe=_URL_SAFE)
        pattern = bootstrap_key_pattern(spec, cores.group(1), cores.group(2))
        bootstrap = sorted({v for k, v in prices.items() if re.match(pattern, k)})
        colour = (_COLOUR_RE.search(text).group(1) or "") if _COLOUR_RE.search(text) else ""  # type: ignore[union-attr]
        extra = "; chip más reciente en la tienda: %s" % newest.upper() if newest else ""
        sheet = self.get(ctx, url)
        product = find_json_ld_product(json_ld_objects(sheet.body)) if sheet.ok else None
        if product:
            offer = first_offer(product["offers"])
            price = parse_number(offer.get("price"))
            verified = matches_spec(str(product.get("name", "")), spec, self.condition, ()) and bootstrap == [price]
            return self.observation(
                spec, url=url, title=str(product.get("name", "")), price_eur=price, currency=str(offer.get("priceCurrency") or "EUR"),
                query_status=ok_status(verified), verified=verified,
                evidence="ld+json Product.offers.price de la ficha; coincide con PRODUCT_SELECTION_BOOTSTRAP.prices[%s]=%s" % (pattern, bootstrap),
                note="Precio oficial; Apple no publica stock en la ficha; color %s; SKU %s%s" % (colour or "?", offer.get("sku"), extra)
                + ("" if verified else " | AUTOCHEQUEO FALLA: ficha %s vs bootstrap %s" % (price, bootstrap)))
        if bootstrap:
            return self.observation(spec, url=url, title=text, price_eur=bootstrap[0], query_status=ok_status(True), verified=True,
                                    evidence="PRODUCT_SELECTION_BOOTSTRAP.prices[%s].amount (página principal)" % pattern,
                                    note="ficha de configuración no leída: %s%s" % (sheet.error, extra))
        return self.observation(spec, url=url, note="sin precio legible")
