"""Clase base de los scrapers: interfaz común (name, mode, run) y ayudas para construir observaciones.

Cada tienda es un módulo independiente. El pipeline aísla las excepciones por tienda; aquí se aíslan
además por configuración, de modo que un fallo con un producto no impide leer los demás.
"""
from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Mapping, Optional

from tracker.config import MODE_SCRAPER, StoreConfig
from tracker.models import (CONDITION_NEW, Observation, ProductSpec, STATUS_BLOCKED, STATUS_ERROR,
                            STATUS_MAINTENANCE, STATUS_NOT_FOUND, STATUS_OK, STATUS_PENDING)
from tracker.net.http import HttpClient, Response

LOG = logging.getLogger("tracker.scrapers")
FAILURE_STATUSES = (STATUS_BLOCKED, STATUS_MAINTENANCE, STATUS_ERROR, STATUS_PENDING)


@dataclass
class ScrapeContext:
    """Lo que recibe un scraper: cliente HTTP, configuraciones a consultar y entorno."""

    http: HttpClient
    specs: list[ProductSpec]
    env: Mapping[str, str]


class Scraper(ABC):
    """Interfaz de un conector de tienda: `name`, `mode` y `run(ctx) -> list[Observation]`."""

    mode: str = MODE_SCRAPER
    condition: str = CONDITION_NEW
    seed_kinds: tuple[str, ...] = ("products", "listings")

    def __init__(self, config: StoreConfig) -> None:
        self.config = config

    @property
    def name(self) -> str:
        """Nombre limpio de la tienda (sin ciudad ni dominio)."""
        return self.config.name

    # ------------------------------------------------------------------ ejecución
    def target_specs(self, ctx: ScrapeContext) -> list[ProductSpec]:
        """Configuraciones que esta tienda debe consultar: las que tienen URLs semilla.

        Una configuración sin semilla en esta tienda NO es un fallo (p. ej. Apple ya no vende el Pro M5 base).
        """
        return [s for s in ctx.specs if any(self.config.seed_urls(s.config_id, k) for k in self.seed_kinds)]

    def run(self, ctx: ScrapeContext) -> list[Observation]:
        """Consulta cada configuración con aislamiento de errores y devuelve las observaciones."""
        rows: list[Observation] = []
        for spec in self.target_specs(ctx):
            try:
                rows.extend(self.scrape_spec(ctx, spec))
            except Exception as exc:  # un producto roto no tumba a los demás
                LOG.exception("%s: fallo con %s", self.name, spec.config_id)
                rows.append(self.observation(spec, query_status=STATUS_ERROR, note="excepción: %r" % exc))
        return rows

    @abstractmethod
    def scrape_spec(self, ctx: ScrapeContext, spec: ProductSpec) -> list[Observation]:
        """Observaciones de UNA configuración en esta tienda."""

    # ------------------------------------------------------------------ ayudas
    def observation(self, spec: ProductSpec, **fields: object) -> Observation:
        """Observación base de esta tienda con valores por defecto coherentes."""
        base = dict(store=self.name, config_id=spec.config_id, condition=self.condition, query_status=STATUS_NOT_FOUND)
        base.update(fields)
        return Observation(**base)  # type: ignore[arg-type]

    def failure(self, spec: ProductSpec, url: str, response: Response, **fields: object) -> Observation:
        """Observación sin lectura para una petición que no dio una ficha legible."""
        status = response.outcome if response.outcome in FAILURE_STATUSES else STATUS_NOT_FOUND
        note = response.error or "HTTP %s sin ficha legible" % response.code
        return self.observation(spec, url=url, query_status=status, note=note, **fields)

    def get(self, ctx: ScrapeContext, url: str) -> Response:
        """Petición a través del cliente respetuoso (robots, pausa, circuito)."""
        return ctx.http.get(self.name, url)

    @staticmethod
    def best_verified(rows: list[Observation]) -> Optional[Observation]:
        """La observación verificada más barata, o None."""
        good = [r for r in rows if r.has_verified_price]
        return min(good, key=lambda r: r.price_eur) if good else None  # type: ignore[arg-type,return-value]


def ok_status(verified: bool) -> str:
    """Estado de consulta según el autochequeo: ok si verificado, not_found si no."""
    return STATUS_OK if verified else STATUS_NOT_FOUND
