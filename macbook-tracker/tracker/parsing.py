"""Utilidades de lectura compartidas por todos los scrapers: JSON-LD, números, disponibilidad, variantes.

Una sola copia de cada función (antes estaban duplicadas en 3-5 scripts).
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Optional
from urllib.parse import urljoin

from tracker.models import (AVAIL_BACKORDER, AVAIL_IN_STOCK, AVAIL_OUT_OF_STOCK, AVAIL_UNKNOWN)

AVAILABILITY_MAP = {
    "InStock": AVAIL_IN_STOCK, "OutOfStock": AVAIL_OUT_OF_STOCK, "SoldOut": AVAIL_OUT_OF_STOCK,
    "BackOrder": AVAIL_BACKORDER, "PreOrder": AVAIL_BACKORDER, "LimitedAvailability": AVAIL_IN_STOCK,
    "Discontinued": AVAIL_OUT_OF_STOCK,
}
_RANGE_RE = re.compile(r"\d\s*(?:[-–—]|\bà\b|\ba\b|\bto\b)\s*\d")
_LD_RE = re.compile(r"<script[^>]*ld\+json[^>]*>(.*?)</script>", re.S)
_MEMORY_TOKEN_RE = re.compile(r"\d+\s?(?:gb|go|tb|to)\b", re.I)


def json_ld_objects(page: str) -> list[dict]:
    """Todos los objetos JSON-LD de la página, aplanados (incluye @graph). Los bloques rotos se ignoran."""
    found: list[Any] = []
    for block in _LD_RE.finditer(page):
        try:
            data = json.loads(block.group(1))
        except ValueError:
            continue
        for item in (data if isinstance(data, list) else [data]):
            found.extend(item["@graph"] if isinstance(item, dict) and "@graph" in item else [item])
    return [obj for obj in found if isinstance(obj, dict)]


def parse_number(value: Any) -> Optional[float]:
    """Número desde texto o número. Admite «1 299,99», «1.299,99», «1299.99». Un RANGO («1299-1429») no es precio."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).replace("\xa0", " ").strip()
    if _RANGE_RE.search(text):
        return None
    cleaned = re.sub(r"[^\d,.]", "", text)
    if not re.search(r"\d", cleaned):
        return None
    if "," in cleaned and "." in cleaned:
        decimal = "," if cleaned.rfind(",") > cleaned.rfind(".") else "."
        thousands = "." if decimal == "," else ","
        cleaned = cleaned.replace(thousands, "").replace(decimal, ".")
    else:
        cleaned = cleaned.replace(",", ".")
    try:
        return float(cleaned)
    except ValueError:
        return None


def availability_code(value: Any) -> str:
    """Normaliza schema.org availability («https://schema.org/InStock») a InStock/OutOfStock/BackOrder/unknown."""
    return AVAILABILITY_MAP.get(str(value or "").rsplit("/", 1)[-1], AVAIL_UNKNOWN)


def first_offer(offers: Any) -> dict:
    """Primera oferta de un campo `offers` (lista, dict o vacío)."""
    if isinstance(offers, list) and offers:
        return offers[0] if isinstance(offers[0], dict) else {}
    return offers if isinstance(offers, dict) else {}


def find_json_ld_product(objects: list[dict], with_offers: bool = True) -> Optional[dict]:
    """Primer objeto JSON-LD de tipo Product (con oferta si with_offers)."""
    for obj in objects:
        if obj.get("@type") == "Product" and (obj.get("offers") or not with_offers):
            return obj
    return None


@dataclass(frozen=True)
class OfferRecord:
    """Una oferta leída de JSON-LD: variante, elemento de lista o ficha."""

    name: str
    price: Optional[float]
    availability: str
    url: str


def _record(name: Any, offer: dict, fallback_url: Any, base_url: str) -> OfferRecord:
    """Construye un OfferRecord resolviendo la URL relativa contra el sitio."""
    url = offer.get("url") or fallback_url or ""
    return OfferRecord(str(name or ""), parse_number(offer.get("price")), availability_code(offer.get("availability")),
                       urljoin(base_url, url) if url else "")


def offer_records(objects: list[dict], base_url: str) -> list[OfferRecord]:
    """Ofertas de variantes (hasVariant), listas (ItemList) y grupos de producto, sin duplicar por URL."""
    records: list[OfferRecord] = []
    for obj in objects:
        node = obj.get("object", obj)
        for variant in node.get("hasVariant") or []:
            records.append(_record(variant.get("name"), first_offer(variant.get("offers")), variant.get("url"), base_url))
        for entry in obj.get("itemListElement") or []:
            item = entry.get("item", {}) if isinstance(entry, dict) else {}
            if isinstance(item, dict) and item.get("offers"):
                records.append(_record(item.get("name"), first_offer(item.get("offers")), item.get("url"), base_url))
        if node.get("@type") == "ProductGroup" and first_offer(node.get("offers")):
            records.append(_record(node.get("name"), first_offer(node["offers"]), node.get("url"), base_url))
    return list({rec.url or rec.name: rec for rec in records}.values())


def variant_from_title(title: str) -> str:
    """Texto que sigue a la última cifra de memoria/disco del título (color, teclado): «Midnight - AZERTY»."""
    tokens = list(_MEMORY_TOKEN_RE.finditer(title or ""))
    tail = title[tokens[-1].end():] if tokens else ""
    return re.sub(r"\s+", " ", tail.strip(" -–/·,()")).strip()


def keyboard_layout(text: str) -> str:
    """AZERTY / QWERTY según el texto, o cadena vacía si no consta."""
    lowered = (text or "").lower()
    return "QWERTY" if "qwerty" in lowered else ("AZERTY" if "azerty" in lowered else "")


def clean_spaces(text: str) -> str:
    """Colapsa espacios y recorta."""
    return re.sub(r"\s+", " ", text or "").strip()
