"""Modelos de datos del rastreador: productos seguidos y observaciones de precio."""
from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from typing import Optional

CONDITION_NEW = "nuevo"
CONDITION_USED = "segunda_mano"
CONDITIONS = (CONDITION_NEW, CONDITION_USED)

STATUS_OK = "ok"
STATUS_BLOCKED = "blocked"
STATUS_MAINTENANCE = "maintenance"
STATUS_ERROR = "error"
STATUS_PENDING = "pending"
STATUS_LINK_ONLY = "link_only"
STATUS_PENDING_OFFICIAL = "pending_official_source"
STATUS_NOT_FOUND = "not_found"
QUERY_STATUSES = (STATUS_OK, STATUS_BLOCKED, STATUS_MAINTENANCE, STATUS_ERROR, STATUS_PENDING,
                  STATUS_LINK_ONLY, STATUS_PENDING_OFFICIAL, STATUS_NOT_FOUND)

AVAIL_IN_STOCK = "InStock"
AVAIL_OUT_OF_STOCK = "OutOfStock"
AVAIL_BACKORDER = "BackOrder"
AVAIL_UNKNOWN = "unknown"

FAMILY_AIR = "air"
FAMILY_PRO = "pro"
FAMILY_CODES = {FAMILY_AIR: "mba", FAMILY_PRO: "mbp"}
FAMILY_NAMES = {FAMILY_AIR: "MacBook Air", FAMILY_PRO: "MacBook Pro"}

CHIP_PATTERN = re.compile(r"^m\d+(pro|max)?$")


@dataclass(frozen=True)
class ProductSpec:
    """Configuración exacta de MacBook que se sigue (nunca se mezcla con otra)."""

    family: str          # "air" | "pro"
    screen_in: int       # 13, 14, 15, 16
    chip: str            # "m5", "m5pro", "m5max", "m6"
    ram_gb: int
    storage_gb: int
    label: str = ""
    status: str = "verified"         # "verified" | "unverified": solo las verificadas se consultan por defecto
    verified_on: str = ""            # fecha (AAAA-MM-DD) y evidencia de que la configuración existe
    availability_note: str = ""      # dónde/cómo se vende (nuevo, segunda mano) según la verificación
    new_range: tuple = ()            # (mín, máx) plausible en euros para nuevo; vacío = rango general
    used_range: tuple = ()           # idem para segunda mano

    @property
    def is_verified(self) -> bool:
        """True si la configuración está confirmada y se consulta por defecto."""
        return self.status == "verified"

    @property
    def config_id(self) -> str:
        """Identificador estable: {familia}-{pantalla}-{chip}-{ram}-{disco} (p. ej. mba-13-m5-16-512)."""
        return config_id_for(self.family, self.screen_in, self.chip, self.ram_gb, self.storage_gb)

    @property
    def generation(self) -> int:
        """Generación del chip (M5 -> 5, M6 -> 6)."""
        return int(re.match(r"m(\d+)", self.chip).group(1))  # type: ignore[union-attr]

    @property
    def display_name(self) -> str:
        """Nombre legible: la etiqueta del catálogo o una generada a partir de los datos."""
        return self.label or default_label(self)


def config_id_for(family: str, screen_in: int, chip: str, ram_gb: int, storage_gb: int) -> str:
    """Construye el config_id estable de una configuración."""
    return "%s-%d-%s-%d-%d" % (FAMILY_CODES[family], screen_in, chip, ram_gb, storage_gb)


def default_label(spec: ProductSpec) -> str:
    """Etiqueta por defecto: «MacBook Air 13" M5 · 16 GB / 512 GB»."""
    chip = spec.chip.upper().replace("PRO", " Pro").replace("MAX", " Max")
    disk = "%d TB" % (spec.storage_gb // 1024) if spec.storage_gb >= 1024 else "%d GB" % spec.storage_gb
    return '%s %d" %s · %d GB / %s' % (FAMILY_NAMES[spec.family], spec.screen_in, chip, spec.ram_gb, disk)


@dataclass
class Observation:
    """Un dato leído (o no) de una tienda para una configuración, en una ejecución concreta."""

    store: str
    config_id: str
    condition: str = CONDITION_NEW
    variant: str = ""
    price_eur: Optional[float] = None
    availability: str = AVAIL_UNKNOWN
    url: str = ""
    query_status: str = STATUS_NOT_FOUND
    verified: bool = False
    suspicious: bool = False   # precio verificado por la tienda pero anómalo frente al histórico: no cuenta
    currency: str = "EUR"
    note: str = ""
    title: str = ""
    evidence: str = ""
    previous_price_eur: Optional[float] = None
    run_id: str = ""
    observed_at: str = ""      # UTC, ISO 8601 con Z
    observed_local: str = ""   # hora de Bélgica, ISO 8601 con desfase

    @property
    def series_key(self) -> tuple[str, str, str, str]:
        """Clave de la serie histórica: (tienda, configuración, condición, variante/artículo)."""
        return (self.store, self.config_id, self.condition, self.variant)

    @property
    def has_verified_price(self) -> bool:
        """True si hay un precio leído en esta ejecución y superó los autochequeos."""
        return bool(self.verified and not self.suspicious and self.price_eur is not None)

    def with_changes(self, **changes: object) -> "Observation":
        """Copia de la observación con campos modificados."""
        return replace(self, **changes)  # type: ignore[arg-type]


@dataclass
class RequestRecord:
    """Una línea del registro de peticiones HTTP de la ejecución."""

    ts: str
    store: str
    url: str
    http: int
    outcome: str
    reason: str = ""
    ms: int = 0


@dataclass
class StoreSummary:
    """Resumen de la consulta a una tienda en una ejecución."""

    store: str
    mode: str
    requests: int = 0
    seconds: float = 0.0
    error: str = ""
    statuses: list[str] = field(default_factory=list)
