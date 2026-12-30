"""Gestión de productos: catálogo, identificador estable y emparejado de texto libre de tienda.

Regla de oro: NUNCA se mezclan configuraciones. Un título solo empareja con una configuración si
coinciden familia, pantalla, chip exacto (M5 != M5 Pro != M5 Max != M6), RAM y disco.
"""
from __future__ import annotations

import html
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Optional

from tracker.models import CHIP_PATTERN, CONDITION_NEW, CONDITION_USED, FAMILY_NAMES, ProductSpec

MATCH_EXACT = "exact"
MATCH_PARTIAL = "partial"
MATCH_NONE = "none"

RAM_VALUES_GB = (8, 16, 18, 24, 32, 36, 48, 64, 96, 128)
DISK_VALUES_GB = (256, 512, 1000, 1024, 2048, 4096, 8192)
SIZES_IN = (13, 14, 15, 16)

# Textos que delatan accesorios, repuestos o generaciones que no seguimos (Intel, MacBook Neo...).
EXCLUDE_RE = re.compile(r"intel|\bneo\b|batterie|coque|chargeur|\bpiece|ecran seul|\ba1\d{3}\b|\bi[3579]\b|housse|support|nano\W?textur")
USED_RE = re.compile(r"reconditionn|refurbish|occasion|seconde main|second hand|tweedehands|gebruikt|\bused\b|seg\.? mano|segunda mano|2e main")

_CHIP_RE = re.compile(r"\bm(\d{1,2})(?: (pro|max))?\b")
_SIZE_UNIT_RE = re.compile(r"\b(13|14|15|16)(?:[.,]\d)?\s?(?:\"|”|″|''|pouces?|inch(?:es)?|zoll|pulgadas)")
_SIZE_BARE_RE = re.compile(r"\b(13|14|15|16)\b(?![.,]\d)(?! ?(?:gb|go|tb|to|tera|cycle))")
_RAM_UNIT_RE = re.compile(r"\b(\d{1,4}) ?(?:gb|go)\b")
_RAM_BARE_RE = re.compile(r"\b(8|16|18|24|32|36|48|64)(?= (?:1|2|4) ?(?:tb|to|tera|t)\b)")
_DISK_TB_RE = re.compile(r"\b(1|2|4|8) ?(?:tb|to|tera|t)\b")
_DISK_BARE_RE = re.compile(r"\b(256|512)\b")


def normalize_text(text: str) -> str:
    """Minúsculas, sin entidades HTML, sin guiones ni espacios raros: base de todas las comparaciones."""
    clean = html.unescape(text or "").lower().replace("\xa0", " ").replace("-", " ").replace("_", " ")
    return re.sub(r"\s+", " ", clean).strip()


@dataclass(frozen=True)
class ParsedTitle:
    """Lo que se puede deducir de un texto libre de tienda (None = el texto no lo dice)."""

    family: Optional[str] = None
    screen_in: Optional[int] = None
    chip: Optional[str] = None
    ram_gb: Optional[int] = None
    storage_gb: Optional[int] = None
    condition_hint: Optional[str] = None
    layout: Optional[str] = None
    excluded: bool = False


def _parse_family(norm: str) -> Optional[str]:
    """Familia por palabra completa: «air» o «pro» (sin tomar «pro» de «m5 pro» como familia primaria)."""
    if re.search(r"\bair\b", norm):
        return "air"
    without_chip = _CHIP_RE.sub(" ", norm)
    return "pro" if re.search(r"\bpro\b", without_chip) else None


def _parse_chip(norm: str) -> Optional[str]:
    """Chip exacto: m5, m5pro, m5max, m6..."""
    match = _CHIP_RE.search(norm)
    return "m%s%s" % (match.group(1), match.group(2) or "") if match else None


def _parse_ram_disk(norm: str) -> tuple[Optional[int], Optional[int]]:
    """RAM y disco en GB. Admite «16 go», «16GB/512GB», «1 To», «16 1tb» y «512» suelto."""
    ram, disk = None, None
    for value in (int(x) for x in _RAM_UNIT_RE.findall(norm)):
        if value in RAM_VALUES_GB and ram is None:
            ram = value
        elif value in DISK_VALUES_GB and disk is None:
            disk = 1024 if value == 1000 else value
    if ram is None:
        bare = _RAM_BARE_RE.search(norm)
        ram = int(bare.group(1)) if bare else None
    if disk is None:
        terabytes = _DISK_TB_RE.search(norm)
        if terabytes:
            disk = int(terabytes.group(1)) * 1024
        else:
            bare_disk = _DISK_BARE_RE.search(norm)
            disk = int(bare_disk.group(1)) if bare_disk else None
    return ram, disk


def _parse_size(norm: str) -> Optional[int]:
    """Pantalla en pulgadas: primero con unidad («14 pouces», 14"), después número suelto."""
    with_unit = _SIZE_UNIT_RE.search(norm)
    if with_unit:
        return int(with_unit.group(1))
    without_ram = _RAM_BARE_RE.sub(" ", norm)
    bare = _SIZE_BARE_RE.search(without_ram)
    return int(bare.group(1)) if bare else None


def parse_title(text: str) -> ParsedTitle:
    """Extrae familia, pantalla, chip, RAM, disco, condición sugerida y teclado de un texto libre."""
    norm = normalize_text(text)
    ram, disk = _parse_ram_disk(norm)
    layout = "qwerty" if "qwerty" in norm else ("azerty" if "azerty" in norm else None)
    return ParsedTitle(
        family=_parse_family(norm), screen_in=_parse_size(norm), chip=_parse_chip(norm), ram_gb=ram, storage_gb=disk,
        condition_hint=CONDITION_USED if USED_RE.search(norm) else None, layout=layout,
        excluded=bool(EXCLUDE_RE.search(norm)))


def match_level(parsed: ParsedTitle, spec: ProductSpec) -> str:
    """exact = todos los datos coinciden; partial = ninguno contradice y faltan pantalla/RAM/disco; none = no es."""
    if parsed.excluded or parsed.family != spec.family or parsed.chip != spec.chip:
        return MATCH_NONE
    pairs = ((parsed.screen_in, spec.screen_in), (parsed.ram_gb, spec.ram_gb), (parsed.storage_gb, spec.storage_gb))
    if any(found is not None and found != wanted for found, wanted in pairs):
        return MATCH_NONE
    return MATCH_EXACT if all(found is not None for found, _ in pairs) else MATCH_PARTIAL


def matches_spec(text: str, spec: ProductSpec, condition: str = CONDITION_NEW,
                 reject_layouts: Iterable[str] = ("qwerty",), allow_partial: bool = False) -> bool:
    """True si el texto describe EXACTAMENTE la configuración (o, con allow_partial, sin contradecirla).

    Nunca empareja un título que se declara de segunda mano con una oferta nueva ni al revés.
    """
    parsed = parse_title(text)
    if parsed.layout in tuple(reject_layouts):
        return False
    if parsed.condition_hint == CONDITION_USED and condition == CONDITION_NEW:
        return False
    level = match_level(parsed, spec)
    return level == MATCH_EXACT or (allow_partial and level == MATCH_PARTIAL)


class Catalog:
    """Catálogo de configuraciones seguidas, indexado por config_id."""

    def __init__(self, specs: Iterable[ProductSpec]) -> None:
        self._specs: dict[str, ProductSpec] = {}
        for spec in specs:
            if spec.config_id in self._specs:
                raise ValueError("configuración duplicada en el catálogo: %s" % spec.config_id)
            self._specs[spec.config_id] = spec

    def __iter__(self):
        return iter(self._specs.values())

    def __len__(self) -> int:
        return len(self._specs)

    def get(self, config_id: str) -> Optional[ProductSpec]:
        """Configuración por identificador, o None si no está en el catálogo."""
        return self._specs.get(config_id)

    def __contains__(self, config_id: object) -> bool:
        return config_id in self._specs

    def verified(self) -> list[ProductSpec]:
        """Solo las configuraciones confirmadas (las que se consultan por defecto)."""
        return [s for s in self if s.is_verified]

    def ids(self) -> list[str]:
        """Identificadores en el orden del catálogo."""
        return list(self._specs)

    def identify(self, text: str, condition: str = CONDITION_NEW, reject_layouts: Iterable[str] = ()) -> Optional[ProductSpec]:
        """Configuración del catálogo que describe EXACTAMENTE el texto, o None."""
        found = [s for s in self if matches_spec(text, s, condition, reject_layouts)]
        return found[0] if len(found) == 1 else None


def _spec_from_table(row: dict) -> ProductSpec:
    """Valida una entrada [[products]] del TOML y construye la ProductSpec."""
    family, chip = str(row["family"]).lower(), str(row["chip"]).lower()
    if family not in FAMILY_NAMES or not CHIP_PATTERN.match(chip):
        raise ValueError("producto inválido en el catálogo: %r" % (row,))
    status = str(row.get("status", "unverified"))
    if status not in ("verified", "unverified"):
        raise ValueError("status inválido (verified|unverified): %r" % status)
    spec = ProductSpec(family=family, screen_in=int(row["screen_in"]), chip=chip, ram_gb=int(row["ram_gb"]),
                       storage_gb=int(row["storage_gb"]), label=str(row.get("label", "")), status=status,
                       verified_on=str(row.get("verified_on", "")), availability_note=str(row.get("availability_note", "")),
                       new_range=tuple(row.get("new_range", ())), used_range=tuple(row.get("used_range", ())))
    if row.get("config_id") and row["config_id"] != spec.config_id:
        raise ValueError("config_id %s no coincide con los datos (%s)" % (row["config_id"], spec.config_id))
    return spec


def load_catalog(path: Path) -> Catalog:
    """Carga config/products.toml."""
    with open(path, "rb") as handle:
        data = tomllib.load(handle)
    return catalog_from_dict(data)


def catalog_from_dict(data: dict) -> Catalog:
    """Construye el catálogo desde un diccionario ya leído del TOML."""
    return Catalog(_spec_from_table(row) for row in data.get("products", []))
