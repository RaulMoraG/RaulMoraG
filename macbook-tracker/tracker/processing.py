"""Limpieza, normalización y validación de observaciones antes de guardarlas.

Garantías: ningún precio llega a la base como «verificado» si es un rango, 0, otra moneda, está fuera de un
rango plausible, contradice la configuración buscada o se desvía de forma anómala del histórico.
"""
from __future__ import annotations

import logging
import math
import statistics
from dataclasses import dataclass, field
from typing import Callable, Iterable, Mapping, Optional

from tracker.models import (CONDITIONS, CONDITION_USED, Observation, ProductSpec, STATUS_ERROR, STATUS_LINK_ONLY,
                            STATUS_NOT_FOUND, STATUS_OK, STATUS_PENDING_OFFICIAL, QUERY_STATUSES)
from tracker.parsing import clean_spaces, parse_number
from tracker.products import Catalog, MATCH_NONE, match_level, parse_title

LOG = logging.getLogger("tracker.processing")
GLOBAL_PRICE_RANGE = (300.0, 6000.0)
LOW_DEVIATION = 0.35      # por debajo de la mediana histórica en más de un 35 % => sospechoso
HIGH_DEVIATION = 0.50     # por encima de la mediana en más de un 50 % => sospechoso
MIN_HISTORY_POINTS = 3    # sin al menos 3 precios históricos no se puede juzgar la desviación
NO_PRICE_STATUSES = (STATUS_LINK_ONLY, STATUS_PENDING_OFFICIAL)

# (config_id, condición) -> (mediana histórica, nº de puntos)
HistoryMedians = Mapping[tuple[str, str], tuple[float, int]]


@dataclass
class Rejection:
    """Observación descartada y motivo (queda en el log, no en el histórico)."""

    observation: Observation
    reason: str


@dataclass
class ProcessingResult:
    """Resultado de procesar una tanda de observaciones."""

    accepted: list[Observation] = field(default_factory=list)
    rejected: list[Rejection] = field(default_factory=list)

    @property
    def suspicious(self) -> list[Observation]:
        """Observaciones con precio anómalo (no verificadas, avisadas en el informe)."""
        return [o for o in self.accepted if o.suspicious]


def plausible_range(spec: ProductSpec, condition: str) -> tuple[float, float]:
    """Rango plausible del catálogo para la configuración y condición, o el rango general."""
    own = spec.used_range if condition == CONDITION_USED else spec.new_range
    return (float(own[0]), float(own[1])) if len(own) == 2 else GLOBAL_PRICE_RANGE


def history_medians(prices: Iterable[tuple[str, str, float]]) -> dict[tuple[str, str], tuple[float, int]]:
    """Medianas del histórico verificado por (config, condición) a partir de tuplas (config, condición, precio)."""
    grouped: dict[tuple[str, str], list[float]] = {}
    for config_id, condition, price in prices:
        grouped.setdefault((config_id, condition), []).append(price)
    return {key: (statistics.median(vals), len(vals)) for key, vals in grouped.items()}


def _demote(obs: Observation, status: str, note: str) -> Observation:
    """Convierte una observación en «sin lectura» conservando el motivo."""
    raw = "" if obs.price_eur is None else " (valor leído sin validar: %s)" % obs.price_eur
    return obs.with_changes(price_eur=None, verified=False, suspicious=False, query_status=status,
                            note=clean_spaces("%s | %s%s" % (obs.note, note, raw)).strip(" |"))


def check_price(obs: Observation, spec: ProductSpec) -> Observation:
    """Errores de extracción: precio no numérico, 0, negativo, moneda distinta de EUR, fuera de rango."""
    price = obs.price_eur
    if price is None:
        return obs
    numeric = parse_number(price)
    if numeric is None or not math.isfinite(numeric) or numeric <= 0:
        return _demote(obs, STATUS_ERROR, "ERROR DE EXTRACCIÓN: precio no numérico o cero")
    if (obs.currency or "EUR").upper() != "EUR":
        return _demote(obs, STATUS_ERROR, "ERROR DE EXTRACCIÓN: moneda %s distinta de EUR" % obs.currency)
    low, high = plausible_range(spec, obs.condition)
    if not low <= numeric <= high:
        return _demote(obs, STATUS_ERROR, "ERROR DE EXTRACCIÓN: precio %.2f fuera del rango plausible %.0f-%.0f" % (numeric, low, high))
    return obs.with_changes(price_eur=round(numeric, 2))


def check_coherence(obs: Observation) -> Observation:
    """verificado <-> precio: sin precio no hay verified; un precio no verificado no se presenta como lectura."""
    if obs.query_status not in QUERY_STATUSES:
        obs = obs.with_changes(query_status=STATUS_ERROR, note=clean_spaces(obs.note + " | estado desconocido"))
    if obs.query_status in NO_PRICE_STATUSES:
        return obs.with_changes(price_eur=None, verified=False)
    if obs.price_eur is None:
        status = STATUS_NOT_FOUND if obs.query_status == STATUS_OK else obs.query_status
        return obs.with_changes(verified=False, query_status=status)
    if obs.suspicious:
        return obs
    if not obs.verified or obs.query_status != STATUS_OK:
        return _demote(obs, STATUS_NOT_FOUND, "precio no verificado por los autochequeos")
    return obs


def check_spec_match(obs: Observation, spec: ProductSpec) -> Optional[str]:
    """Motivo de descarte si el título contradice la configuración buscada (pantalla/chip/RAM/disco/familia)."""
    if not obs.title or obs.query_status != STATUS_OK:
        return None
    parsed = parse_title(obs.title)
    if match_level(parsed, spec) == MATCH_NONE or parsed.excluded:
        return "la configuración leída (%r) no coincide con %s" % (obs.title[:90], spec.config_id)
    if parsed.condition_hint == CONDITION_USED and obs.condition != CONDITION_USED:
        return "el título declara segunda mano pero la oferta es 'nuevo'"
    return None


def check_anomaly(obs: Observation, medians: Optional[HistoryMedians]) -> Observation:
    """Marca como sospechoso un precio verificado que se desvía mucho de la mediana histórica de su config/condición."""
    if not medians or not obs.has_verified_price:
        return obs
    median, points = medians.get((obs.config_id, obs.condition), (0.0, 0))
    if points < MIN_HISTORY_POINTS or median <= 0:
        return obs
    price = obs.price_eur or 0.0
    if price < median * (1 - LOW_DEVIATION) or price > median * (1 + HIGH_DEVIATION):
        reason = "PRECIO ANORMAL: %.2f € frente a la mediana histórica %.2f € (%d datos); no se usa como mejor precio" % (price, median, points)
        return obs.with_changes(verified=False, suspicious=True, note=clean_spaces("%s | %s" % (obs.note, reason)).strip(" |"))
    return obs


def normalize(obs: Observation, canonical_store: Optional[Callable[[str], str]]) -> Observation:
    """Nombre de tienda limpio, espacios colapsados, URL recortada."""
    store = canonical_store(obs.store) if canonical_store else obs.store
    return obs.with_changes(store=clean_spaces(store), variant=clean_spaces(obs.variant), url=obs.url.strip(),
                            title=clean_spaces(obs.title), note=clean_spaces(obs.note))


def _quality(obs: Observation) -> tuple[int, int]:
    """Orden de preferencia ante duplicados: verificada, con precio."""
    return (int(obs.has_verified_price), int(obs.price_eur is not None))


def process_observations(observations: Iterable[Observation], catalog: Catalog, medians: Optional[HistoryMedians] = None,
                         canonical_store: Optional[Callable[[str], str]] = None) -> ProcessingResult:
    """Valida y normaliza una tanda. Devuelve las aceptadas (posiblemente degradadas) y las descartadas con motivo."""
    result = ProcessingResult()
    best: dict[tuple, Observation] = {}
    for raw in observations:
        spec = catalog.get(raw.config_id)
        if spec is None:
            result.rejected.append(Rejection(raw, "configuración desconocida: %r" % raw.config_id))
            continue
        if raw.condition not in CONDITIONS:
            result.rejected.append(Rejection(raw, "condición inválida: %r" % raw.condition))
            continue
        obs = normalize(raw, canonical_store)
        mismatch = check_spec_match(obs, spec)
        if mismatch:
            result.rejected.append(Rejection(raw, mismatch))
            continue
        obs = check_anomaly(check_coherence(check_price(obs, spec)), medians)
        current = best.get(obs.series_key)
        if current is None or _quality(obs) > _quality(current):
            if current is not None:
                result.rejected.append(Rejection(current, "duplicado sustituido por una lectura mejor de %s" % (obs.series_key,)))
            best[obs.series_key] = obs
        else:
            result.rejected.append(Rejection(raw, "duplicado de %s" % (obs.series_key,)))
    result.accepted = list(best.values())
    for item in result.rejected:
        LOG.warning("observación descartada: %s", item.reason)
    return result
