#!/usr/bin/env python3
"""tracker_bundle.py: seguimiento de precios de MacBook en un solo archivo (generado por tools/bundle.py).
NO editar a mano: modificar el paquete tracker/ y volver a generar."""
from __future__ import annotations


# ====================================================================== tracker
"""Seguimiento diario de precios de MacBook en tiendas belgas (uso personal, no comercial)."""

__version__ = "1.0.0"

# ====================================================================== tracker.models
"""Modelos de datos del rastreador: productos seguidos y observaciones de precio."""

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

# ====================================================================== tracker.analysis
"""Análisis de precios: comparación con el histórico, variaciones, ventanas de 7/30 días y oportunidades.

Reglas de honestidad: «día anterior» = ejecución anterior CON lectura verificada de esa serie (se indica su fecha);
nunca se presenta un dato antiguo como actual; nuevo y segunda mano se analizan SIEMPRE por separado.
"""

import datetime as dt
import statistics
from dataclasses import dataclass, field
from typing import Mapping, Optional, Sequence

LABEL_DOWN, LABEL_UP, LABEL_SAME = "bajo", "subio", "sin_cambios"
LABEL_NEW, LABEL_GONE, LABEL_NO_STOCK = "nueva_oferta", "desaparecido", "sin_stock"
LABEL_NO_READING, LABEL_SUSPICIOUS, LABEL_LINK = "sin_lectura", "sospechoso", "solo_enlace"
MIN_POINTS_FOR_AVERAGE = 3
CHART_DAYS = 30

REASONS = {
    STATUS_MAINTENANCE: "mantenimiento de la web", STATUS_BLOCKED: "reto anti-bot (no se intenta superar)",
    STATUS_ERROR: "error de red o de la web", STATUS_PENDING: "pendiente (no se pudo consultar)",
    STATUS_PENDING_OFFICIAL: "pendiente de fuente oficial (feed/API)", STATUS_LINK_ONLY: "solo enlace (sin consulta)",
    STATUS_NOT_FOUND: "configuración no encontrada o sin stock en la web",
}


@dataclass(frozen=True)
class Stats:
    """Mínimo, máximo y media de una serie de precios."""

    n: int
    minimum: float
    maximum: float
    mean: float


@dataclass(frozen=True)
class WindowStats:
    """Estadísticas de una ventana de N días con variación entre su primer y último dato."""

    days: int
    stats: Optional[Stats]
    first: Optional[float] = None
    last: Optional[float] = None

    @property
    def change_eur(self) -> Optional[float]:
        """Variación en euros entre el primer y el último precio de la ventana."""
        return None if self.first is None or self.last is None else round(self.last - self.first, 2)

    @property
    def change_pct(self) -> Optional[float]:
        """Variación porcentual entre el primer y el último precio de la ventana."""
        return None if not self.first or self.last is None else round((self.last - self.first) / self.first * 100, 2)


@dataclass
class SeriesAnalysis:
    """Estado de una serie (tienda, config, condición, variante) en la ejecución analizada."""

    obs: Observation
    label: str
    price: Optional[float] = None
    previous_price: Optional[float] = None
    previous_date: str = ""
    delta_eur: Optional[float] = None
    delta_pct: Optional[float] = None
    reason: str = ""
    stats_all: Optional[Stats] = None
    w7: Optional[WindowStats] = None
    w30: Optional[WindowStats] = None

    @property
    def key(self) -> tuple[str, str, str, str]:
        """Clave de la serie."""
        return self.obs.series_key


@dataclass
class Opportunity:
    """Oferta interesante: ahorro frente al precio anterior y/o frente a la media de 30 días."""

    series: SeriesAnalysis
    saving_vs_previous: float = 0.0
    saving_vs_previous_pct: float = 0.0
    saving_vs_avg30: float = 0.0
    saving_vs_avg30_pct: float = 0.0

    @property
    def best_saving(self) -> float:
        """El mayor de los dos ahorros (para ordenar)."""
        return max(self.saving_vs_previous, self.saving_vs_avg30)


@dataclass
class GroupAnalysis:
    """Una (configuración, condición): sus series, mejor precio y evolución. Nuevo y usado nunca se mezclan."""

    config_id: str
    condition: str
    series: list[SeriesAnalysis] = field(default_factory=list)
    best: Optional[SeriesAnalysis] = None
    previous_best_price: Optional[float] = None
    previous_best_date: str = ""
    best_delta_eur: Optional[float] = None
    best_delta_pct: Optional[float] = None
    chart: list[tuple[str, float]] = field(default_factory=list)   # (fecha local, mejor precio verificado del día)
    chart_w30: Optional[WindowStats] = None
    opportunities: list[Opportunity] = field(default_factory=list)

    def priced(self) -> list[SeriesAnalysis]:
        """Series con precio verificado hoy y en stock, de menor a mayor precio."""
        rows = [s for s in self.series if s.label in (LABEL_DOWN, LABEL_UP, LABEL_SAME, LABEL_NEW) and s.price is not None]
        return sorted(rows, key=lambda s: (s.price, s.obs.store))  # type: ignore[arg-type,return-value]


@dataclass
class StoreStatus:
    """Resultado de una tienda en la ejecución."""

    store: str
    mode: str
    responded: bool
    reason: str
    url: str = ""


@dataclass
class Analysis:
    """Resultado completo del análisis de una ejecución."""

    run_id: str
    run_date: str
    previous_run_date: str
    groups: list[GroupAnalysis]
    stores: list[StoreStatus]
    counts: dict[str, int]
    overall_pct: Optional[float]
    history_days: int

    def groups_for(self, condition: str) -> list[GroupAnalysis]:
        """Grupos de una condición (nuevo o segunda_mano)."""
        return [g for g in self.groups if g.condition == condition]

    @property
    def stores_queried(self) -> list[StoreStatus]:
        """Tiendas realmente consultadas (excluye solo-enlace y pendientes de fuente oficial)."""
        return [s for s in self.stores if s.mode not in (STATUS_LINK_ONLY, STATUS_PENDING_OFFICIAL)]


# ---------------------------------------------------------------------- utilidades de series
def local_day(obs: Observation) -> str:
    """Fecha local (AAAA-MM-DD) de una observación."""
    return (obs.observed_local or obs.observed_at)[:10]


def dmy(iso_day: str) -> str:
    """AAAA-MM-DD -> DD/MM/AAAA."""
    return dt.date.fromisoformat(iso_day).strftime("%d/%m/%Y")


def verified_points(history: Sequence[Observation], key: tuple, before_run: Optional[str] = None) -> list[Observation]:
    """Lecturas verificadas (no sospechosas) de una serie, en orden cronológico, opcionalmente anteriores a una ejecución."""
    return [o for o in history if o.series_key == key and o.has_verified_price and o.availability != AVAIL_OUT_OF_STOCK
            and (before_run is None or o.run_id != before_run) and o.price_eur is not None]


def make_stats(prices: Sequence[float]) -> Optional[Stats]:
    """Estadísticas de una lista de precios, o None si está vacía."""
    return Stats(len(prices), min(prices), max(prices), round(statistics.fmean(prices), 2)) if prices else None


def window(points: Sequence[Observation], days: int, today: str) -> WindowStats:
    """Estadísticas de las lecturas de los últimos `days` días (fecha local) hasta `today` incluido."""
    start = (dt.date.fromisoformat(today) - dt.timedelta(days=days)).isoformat()
    inside = [p for p in points if start < local_day(p) <= today]
    prices = [p.price_eur for p in inside if p.price_eur is not None]
    return WindowStats(days, make_stats(prices), prices[0] if prices else None, prices[-1] if prices else None)


# ---------------------------------------------------------------------- clasificación diaria
def _no_reading_label(obs: Observation) -> tuple[str, str]:
    """Etiqueta y motivo de una observación sin precio verificado hoy."""
    if obs.suspicious:
        return LABEL_SUSPICIOUS, "precio anormal frente al histórico (no se usa)"
    if obs.query_status == STATUS_LINK_ONLY:
        return LABEL_LINK, REASONS[STATUS_LINK_ONLY]
    return LABEL_NO_READING, REASONS.get(obs.query_status, "sin lectura")


def classify_today(obs: Observation, previous: Optional[Observation]) -> SeriesAnalysis:
    """Clasifica una observación de hoy frente a la lectura verificada anterior de su serie."""
    series = SeriesAnalysis(obs=obs, label=LABEL_NEW)
    if obs.has_verified_price and obs.availability == AVAIL_OUT_OF_STOCK:
        series.label, series.reason, series.price = LABEL_NO_STOCK, "agotado en la tienda", obs.price_eur
        return series
    if not obs.has_verified_price:
        series.label, series.reason = _no_reading_label(obs)
        if previous is not None and obs.query_status in (STATUS_NOT_FOUND, STATUS_OK) and not obs.suspicious:
            series.label, series.reason = LABEL_GONE, "ya no aparece o no hay stock (última lectura %s)" % dmy(local_day(previous))
        return series
    series.price = obs.price_eur
    if previous is None:
        return series
    series.previous_price, series.previous_date = previous.price_eur, local_day(previous)
    series.delta_eur = round(series.price - previous.price_eur, 2)  # type: ignore[operator]
    series.delta_pct = round(series.delta_eur / previous.price_eur * 100, 2) if previous.price_eur else None
    series.label = LABEL_DOWN if series.delta_eur < 0 else (LABEL_UP if series.delta_eur > 0 else LABEL_SAME)
    return series


def _fill_stats(series: SeriesAnalysis, history: Sequence[Observation], today: str) -> None:
    """Mín/máx/media histórica (incluye hoy) y ventanas 7/30 días de la serie."""
    points = verified_points(history, series.key)
    series.stats_all = make_stats([p.price_eur for p in points if p.price_eur is not None])
    series.w7, series.w30 = window(points, 7, today), window(points, 30, today)


def _gone_series(history: Sequence[Observation], run_id: str, previous_run: Optional[str],
                 responded: set[tuple[str, str, str]]) -> list[SeriesAnalysis]:
    """Series que estaban verificadas en la ejecución anterior y hoy no aparecen, aunque la tienda sí respondió."""
    today_keys = {o.series_key for o in history if o.run_id == run_id}
    gone = []
    for obs in history:
        if obs.run_id == previous_run and obs.has_verified_price and obs.series_key not in today_keys \
                and (obs.store, obs.config_id, obs.condition) in responded:
            row = SeriesAnalysis(obs=obs.with_changes(run_id=run_id, price_eur=None, verified=False, query_status=STATUS_NOT_FOUND),
                                 label=LABEL_GONE, reason="ya no aparece (última lectura %s)" % dmy(local_day(obs)))
            gone.append(row)
    return gone


# ---------------------------------------------------------------------- gráfico y oportunidades
def daily_best(history: Sequence[Observation], config_id: str, condition: str, today: str, days: int = CHART_DAYS) -> list[tuple[str, float]]:
    """Mejor precio verificado de cada día (última ejecución del día) en los últimos `days` días."""
    start = (dt.date.fromisoformat(today) - dt.timedelta(days=days)).isoformat()
    runs: dict[str, tuple[str, str]] = {}
    for obs in history:
        if obs.config_id == config_id and obs.condition == condition and start < local_day(obs) <= today:
            current = runs.get(local_day(obs))
            if current is None or obs.observed_at >= current[0]:
                runs[local_day(obs)] = (obs.observed_at, obs.run_id)
    points = []
    for day, (_, run_id) in sorted(runs.items()):
        prices = [o.price_eur for o in history if o.run_id == run_id and o.config_id == config_id and o.condition == condition
                  and o.has_verified_price and o.availability != AVAIL_OUT_OF_STOCK and o.price_eur is not None]
        if prices:
            points.append((day, min(prices)))
    return points


def build_opportunities(group: GroupAnalysis) -> list[Opportunity]:
    """Ofertas con ahorro > 0 frente al precio anterior o a la media de 30 días (solo datos verificados y en stock)."""
    found = []
    for series in group.priced():
        saving_prev = max(-(series.delta_eur or 0.0), 0.0)
        w30 = series.w30
        avg = w30.stats.mean if w30 and w30.stats and w30.stats.n >= MIN_POINTS_FOR_AVERAGE else None
        saving_avg = max(avg - series.price, 0.0) if avg and series.price is not None else 0.0
        if saving_prev > 0 or saving_avg > 0:
            found.append(Opportunity(
                series, round(saving_prev, 2), round(-(series.delta_pct or 0.0), 2) if saving_prev else 0.0,
                round(saving_avg, 2), round(saving_avg / avg * 100, 2) if avg and saving_avg else 0.0))
    return sorted(found, key=lambda o: o.best_saving, reverse=True)


# ---------------------------------------------------------------------- tiendas
def store_statuses(run_obs: Sequence[Observation], store_modes: Mapping[str, str]) -> list[StoreStatus]:
    """Estado de cada tienda: respondió bien (alguna lectura de estado ok) o el motivo de la falta de lectura."""
    result = []
    for store, mode in store_modes.items():
        rows = [o for o in run_obs if o.store == store]
        url = rows[0].url if rows else ""
        if mode == "link_only":
            result.append(StoreStatus(store, STATUS_LINK_ONLY, False, REASONS[STATUS_LINK_ONLY], url))
        elif any(o.query_status == STATUS_OK for o in rows):
            result.append(StoreStatus(store, "official_feed" if mode == "official_feed" else mode, True, "respondió correctamente", url))
        elif mode == "official_feed":
            result.append(StoreStatus(store, STATUS_PENDING_OFFICIAL, False, REASONS[STATUS_PENDING_OFFICIAL], url))
        else:
            worst = next((o for o in rows if o.query_status not in (STATUS_OK, STATUS_NOT_FOUND)), rows[0] if rows else None)
            detail = REASONS.get(worst.query_status, "sin lectura") if worst else "sin consulta"
            note = (": " + worst.note[:140]) if worst and worst.note else ""
            result.append(StoreStatus(store, mode, False, detail + note, worst.url if worst else ""))
    return result


# ---------------------------------------------------------------------- análisis completo
def previous_run_id(history: Sequence[Observation], run_id: str) -> Optional[str]:
    """Última ejecución de una JORNADA anterior (hora de Bélgica) a la de `run_id`: una repetición el mismo día no cuenta."""
    stamps: dict[str, str] = {}
    days: dict[str, str] = {}
    for obs in history:
        stamps[obs.run_id] = min(obs.observed_at, stamps.get(obs.run_id, obs.observed_at))
        days[obs.run_id] = min(local_day(obs), days.get(obs.run_id, local_day(obs)))
    today = days.get(run_id)
    older = [(stamps[rid], rid) for rid in stamps if today and days[rid] < today]
    return max(older)[1] if older else None


def _previous_reading(history: Sequence[Observation], key: tuple, run_id: str, today: str) -> Optional[Observation]:
    """Última lectura verificada de la serie en una jornada ANTERIOR a la actual."""
    earlier = [o for o in verified_points(history, key, before_run=run_id) if local_day(o) < today]
    return earlier[-1] if earlier else None


def _analyse_group(history: Sequence[Observation], run_obs: Sequence[Observation], config_id: str, condition: str,
                   today: str, previous_run: Optional[str], run_id: str, responded: set) -> GroupAnalysis:
    """Análisis de una (configuración, condición)."""
    group = GroupAnalysis(config_id, condition)
    for obs in (o for o in run_obs if o.config_id == config_id and o.condition == condition):
        series = classify_today(obs, _previous_reading(history, obs.series_key, run_id, today))
        _fill_stats(series, history, today)
        group.series.append(series)
    group.series += [s for s in _gone_series(history, run_id, previous_run, responded)
                     if s.obs.config_id == config_id and s.obs.condition == condition]
    priced = group.priced()
    group.best = priced[0] if priced else None
    group.chart = daily_best(history, config_id, condition, today)
    group.chart_w30 = WindowStats(30, make_stats([p for _, p in group.chart]), group.chart[0][1] if group.chart else None,
                                  group.chart[-1][1] if group.chart else None)
    _fill_best_delta(group, history, run_id, today)
    group.opportunities = build_opportunities(group)
    return group


def _fill_best_delta(group: GroupAnalysis, history: Sequence[Observation], run_id: str, today: str) -> None:
    """Variación del mejor precio frente al mejor precio de la última jornada anterior con lectura."""
    if group.best is None or group.best.price is None:
        return
    earlier = [o for o in history if o.config_id == group.config_id and o.condition == group.condition and o.run_id != run_id
               and local_day(o) < today and o.has_verified_price and o.availability != AVAIL_OUT_OF_STOCK and o.price_eur is not None]
    if not earlier:
        return
    last_run = max(earlier, key=lambda o: o.observed_at).run_id
    prior = [o for o in earlier if o.run_id == last_run]
    best_prior = min(prior, key=lambda o: o.price_eur)  # type: ignore[arg-type,return-value]
    group.previous_best_price, group.previous_best_date = best_prior.price_eur, local_day(best_prior)
    group.best_delta_eur = round(group.best.price - best_prior.price_eur, 2)  # type: ignore[operator]
    group.best_delta_pct = round(group.best_delta_eur / best_prior.price_eur * 100, 2) if best_prior.price_eur else None


def analyse(history: Sequence[Observation], run_id: str, store_modes: Mapping[str, str], config_ids: Sequence[str]) -> Analysis:
    """Analiza la ejecución `run_id` frente a todo el histórico (que incluye esa ejecución)."""
    run_obs = [o for o in history if o.run_id == run_id]
    if not run_obs:
        raise ValueError("la ejecución %s no tiene observaciones" % run_id)
    today, previous_run = local_day(run_obs[0]), previous_run_id(history, run_id)
    responded = {(o.store, o.config_id, o.condition) for o in run_obs if o.query_status in (STATUS_OK, STATUS_NOT_FOUND)}
    groups = []
    for config_id in config_ids:
        for condition in CONDITIONS:
            if any(o.config_id == config_id and o.condition == condition for o in run_obs):
                groups.append(_analyse_group(history, run_obs, config_id, condition, today, previous_run, run_id, responded))
    counts = {label: sum(1 for g in groups for s in g.series if s.label == label)
              for label in (LABEL_DOWN, LABEL_UP, LABEL_SAME, LABEL_NEW, LABEL_GONE, LABEL_NO_STOCK, LABEL_NO_READING, LABEL_SUSPICIOUS)}
    pcts = [s.delta_pct for g in groups for s in g.series if s.delta_pct is not None]
    prev_date = next((local_day(o) for o in history if o.run_id == previous_run), "")
    days = len({local_day(o) for o in history if o.has_verified_price})
    return Analysis(run_id, today, prev_date, groups, store_statuses(run_obs, store_modes), counts,
                    round(statistics.fmean(pcts), 2) if pcts else None, days)

# ====================================================================== tracker.embedded
"""Configuración embebida por tools/bundle.py."""
EMBEDDED_CONFIG = {'products.toml': '# Catálogo de configuraciones que se siguen. Cada una es un producto DISTINTO con su config_id estable\n#   {familia}-{pantalla}-{chip}-{ram}-{disco}   p. ej. mba-13-m5-16-512\n# Para añadir un producto: copia un bloque, rellénalo SOLO con datos confirmados en una fuente real,\n# pon status = "unverified" hasta confirmarlo y añade URLs semilla en stores.toml.\n#\n# status = "verified"   -> se consulta por defecto.\n# status = "unverified" -> NO se consulta (hay que verificar que la configuración existe y se vende).\n# new_range / used_range = rango plausible en euros (comprobación de cordura, no son precios reales).\n# Variantes que NO se mezclan con la configuración base: GPU de más núcleos, pantalla nano-texturizada, QWERTY.\n\n[[products]]\nfamily = "air"\nscreen_in = 13\nchip = "m5"\nram_gb = 16\nstorage_gb = 512\nlabel = \'MacBook Air 13" M5 · 16 GB / 512 GB\'\nstatus = "verified"\nverified_on = "2026-12-30"\navailability_note = "Apple Store BE (chip M5, CPU 10 núcleos, GPU 8 núcleos como configuración base; existen variantes GPU 10, 24 GB y 1 TB que NO se mezclan), Coolblue, MediaMarkt (AZERTY) y segunda mano en Cash Converters. Evidencia: apple_air.html del 30/12/2026."\nnew_range = [900, 2200]\nused_range = [500, 2200]\n\n[[products]]\nfamily = "pro"\nscreen_in = 14\nchip = "m6"\nram_gb = 16\nstorage_gb = 1024\nlabel = \'MacBook Pro 14" M6 · 16 GB / 1 TB\'\nstatus = "verified"\nverified_on = "2026-12-30"\navailability_note = "Apple Store BE (M6, CPU 12 / GPU 12 núcleos, Argent y Noir sidéral; la versión con vidrio nano-texturizado es otra variante más cara y NO se mezcla), Coolblue y MediaMarkt (solo AZERTY). Evidencia: apple_pro.html del 30/12/2026."\nnew_range = [1500, 3500]\nused_range = [800, 3500]\n\n[[products]]\nfamily = "pro"\nscreen_in = 14\nchip = "m5"\nram_gb = 16\nstorage_gb = 1024\nlabel = \'MacBook Pro 14" M5 · 16 GB / 1 TB\'\nstatus = "verified"\nverified_on = "2026-12-30"\navailability_note = "Apple BE ya NO lo vende nuevo (su catálogo Pro solo tiene M6 y M5 Pro/Max): stock residual en terceros, puede agotarse. Fuentes: Coolblue (nuevo, ficha 971049) y Cash Converters (segunda mano). Chip M5 base: NO es M5 Pro ni M5 Max."\nnew_range = [1300, 3200]\nused_range = [800, 3000]\n', 'stores.toml': '# Tiendas: modo, URLs semilla por configuración y opciones. La lógica no contiene URLs.\n#\n# mode = "scraper" | "official_feed" | "link_only"\n# implementation = clase en tracker/scrapers/registry.py\n# pending = true -> conector listo pero sin acceso desde el entorno (p. ej. robots.txt ilegible): solo se intenta robots.txt.\n# seeds.<config_id>: products = fichas conocidas; listings = páginas de listado/categoría; links = solo enlaces.\n# Una configuración SIN semilla en una tienda simplemente no se consulta allí (no es un fallo).\n\n[settings]\ntime_budget_s = 480      # presupuesto total de tiempo por ejecución (TRACKER_BUDGET_S lo sustituye)\nmin_delay_s = 1.5        # pausa mínima entre peticiones al mismo sitio (se respeta Crawl-delay si es mayor)\ndb_path = "data/prices.db"\nout_dir = "out"\n\n# ------------------------------------------------------------------ scrapers autorizados por el usuario\n[stores.apple]\nname = "Apple Store"\nimplementation = "apple"\nmode = "scraper"\naliases = ["Apple Store BE", "Apple"]\n[stores.apple.seeds.mba-13-m5-16-512]\nlistings = ["https://www.apple.com/be-fr/shop/buy-mac/macbook-air"]\n[stores.apple.seeds.mbp-14-m6-16-1024]\nlistings = ["https://www.apple.com/be-fr/shop/buy-mac/macbook-pro"]\n\n[stores.coolblue]\nname = "Coolblue"\nimplementation = "coolblue"\nmode = "scraper"\naliases = ["Coolblue.be"]\n[stores.coolblue.seeds.mba-13-m5-16-512]\nproducts = ["https://www.coolblue.be/fr/produit/976860/apple-macbook-air-13-pouces-m5-cpu-10-coeurs-gpu-8-coeurs-16-go-512-go-minuit-azerty.html"]\nlistings = ["https://www.coolblue.be/fr/ordinateurs-portables/apple-macbook/apple-macbook-air/apple-macbook-air-m5"]\n[stores.coolblue.seeds.mbp-14-m6-16-1024]\nproducts = ["https://www.coolblue.be/en/product/988264/apple-macbook-pro-14-inches-m6-16gb-1tb-black-azerty.html"]\nlistings = ["https://www.coolblue.be/fr/ordinateurs-portables/apple-macbook/apple-macbook-pro"]\n[stores.coolblue.seeds.mbp-14-m5-16-1024]\nproducts = ["https://www.coolblue.be/fr/produit/971049/apple-macbook-pro-14-pouces-m5-2025-16-go-1-to-noir-azerty.html"]\nlistings = ["https://www.coolblue.be/fr/ordinateurs-portables/apple-macbook/apple-macbook-pro"]\n\n[stores.mediamarkt]\nname = "MediaMarkt"\nimplementation = "mediamarkt"\nmode = "scraper"\naliases = ["MediaMarkt.be"]\n[stores.mediamarkt.seeds.mba-13-m5-16-512]\nproducts = ["https://www.mediamarkt.be/fr/product/_apple-macbook-air-13-pouces-m5-16-gb-512-gb-midnight-azerty-2222821.html"]\nlistings = ["https://www.mediamarkt.be/fr/category/macbook-air-0402.html"]\n[stores.mediamarkt.seeds.mbp-14-m6-16-1024]\nproducts = ["https://www.mediamarkt.be/fr/product/_apple-macbook-pro-2026-14-pouces-m6-12c-cpu12c-gpu-16-gb-1tb-azerty-space-black-2259515.html"]\nlistings = ["https://www.mediamarkt.be/fr/category/apple-macbook-pro-m6-2026-4367.html", "https://www.mediamarkt.be/fr/category/macbook-pro-0152.html"]\n[stores.mediamarkt.seeds.mbp-14-m5-16-1024]\nlistings = ["https://www.mediamarkt.be/fr/category/macbook-pro-0152.html"]\n\n# Segunda mano. SOLO la categoría y las fichas; su buscador interno está prohibido por robots.txt.\n[stores.cashconverters]\nname = "Cash Converters"\nimplementation = "cashconverters"\nmode = "scraper"\naliases = ["Cash Converters BE", "Cash Converters (Bruxelles)"]\n[stores.cashconverters.options]\ncategory_url = "https://www.cashconverters.be/fr/135-ordinateurs-portables"\nmax_pages = 90      # páginas de la categoría (?page=N)\nmax_sheets = 25     # fichas máximas a abrir por configuración (las candidatas más baratas primero)\nkeep = 5            # artículos en stock que se guardan por configuración\n\n# ------------------------------------------------------------------ conectores listos pero PENDIENTES\n[stores.vandenborre]\nname = "Vanden Borre"\nimplementation = "vandenborre"\nmode = "scraper"\npending = true\nnote = "Pendiente: desde el entorno actual da error de red/500 y su robots.txt no se puede leer, así que no se pide nada."\n[stores.vandenborre.seeds.mba-13-m5-16-512]\nproducts = ["https://www.vandenborre.be/apple-macbook/macbook-air-m5-2026-13-inch-16-gb-512-gb-midnight"]\nlistings = ["https://www.vandenborre.be/apple-macbook"]\n[stores.vandenborre.seeds.mbp-14-m6-16-1024]\nproducts = ["https://www.vandenborre.be/apple-macbook/macbook-pro-m6-2026-14-inch-16-gb-1-tb-silver", "https://www.vandenborre.be/apple-macbook/macbook-pro-m6-2026-14-inch-16-gb-1-tb-space-black"]\nlistings = ["https://www.vandenborre.be/apple-macbook"]\n[stores.vandenborre.seeds.mbp-14-m5-16-1024]\nlistings = ["https://www.vandenborre.be/apple-macbook"]\n\n[stores.krefel]\nname = "Krefel"\nimplementation = "krefel"\nmode = "scraper"\npending = true\nnote = "Pendiente: su CDN responde HTTP 500 y su robots.txt no se puede leer desde el entorno actual: no se pide nada."\n[stores.krefel.seeds.mba-13-m5-16-512]\nlistings = ["https://www.krefel.be/fr/chercher?q=macbook"]\n[stores.krefel.seeds.mbp-14-m6-16-1024]\nlistings = ["https://www.krefel.be/fr/chercher?q=macbook"]\n[stores.krefel.seeds.mbp-14-m5-16-1024]\nlistings = ["https://www.krefel.be/fr/chercher?q=macbook"]\n\n# ------------------------------------------------------------------ fuente oficial (feed CSV de afiliados / API)\n[stores.fnac]\nname = "Fnac"\nimplementation = "official_feed"\nmode = "official_feed"\naliases = ["Fnac BE"]\nnote = "Sin acceso automatizado (DataDome): solo enlace hasta tener un feed de afiliados."\n[stores.fnac.options]\nenv = "FNAC_FEED_PATH"\nlink = "https://www.fr.fnac.be/Apple-Macbook-Air-13-Apple-M5-CPU-10-coeurs-GPU-8-coeurs-16-Go-RAM-512-Go-SSD-Midnight/a20616205"\n\n[stores.kieskeurig]\nname = "Kieskeurig"\nimplementation = "official_feed"\nmode = "official_feed"\nnote = "Sin acceso automatizado (reto JS): solo enlace hasta tener un feed de afiliados."\n[stores.kieskeurig.options]\nenv = "KIESKEURIG_FEED_PATH"\nlink = "https://www.kieskeurig.be/fr/search?q=macbook+air+m5"\n\n# ------------------------------------------------------------------ solo enlaces (cero peticiones)\n[stores.amazon]\nname = "Amazon"\nimplementation = "link_only"\nmode = "link_only"\naliases = ["Amazon.fr"]\n[stores.amazon.seeds.mba-13-m5-16-512]\nlinks = ["https://www.amazon.fr/dp/B0GR1YQD11", "https://www.amazon.fr/dp/B0GR17QD25", "https://www.amazon.fr/dp/B0GR1W24CR", "https://www.amazon.fr/dp/B0GR1YRHN1", "https://www.amazon.fr/dp/B0GR1NZG2X"]\n[stores.amazon.seeds.mbp-14-m6-16-1024]\nlinks = ["https://www.amazon.fr/dp/B0HPGLPYVN", "https://www.amazon.fr/dp/B0HPGTCQG3"]\n\n[stores.bol]\nname = "Bol.com"\nimplementation = "link_only"\nmode = "link_only"\naliases = ["Bol", "Bol.com BE"]\n[stores.bol.seeds.mba-13-m5-16-512]\nlinks = ["https://www.bol.com/be/fr/s/?searchtext=macbook+air+m5"]\n[stores.bol.seeds.mbp-14-m6-16-1024]\nlinks = ["https://www.bol.com/be/fr/s/?searchtext=macbook+pro+m6"]\n[stores.bol.seeds.mbp-14-m5-16-1024]\nlinks = ["https://www.bol.com/be/fr/s/?searchtext=macbook+pro+14+m5"]\n'}

# ====================================================================== tracker.products
"""Gestión de productos: catálogo, identificador estable y emparejado de texto libre de tienda.

Regla de oro: NUNCA se mezclan configuraciones. Un título solo empareja con una configuración si
coinciden familia, pantalla, chip exacto (M5 != M5 Pro != M5 Max != M6), RAM y disco.
"""

import html
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Optional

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

# ====================================================================== tracker.config
"""Carga de configuración (config/products.toml y config/stores.toml), separada de la lógica.

Orden de búsqueda de la carpeta de configuración: --config-dir / TRACKER_CONFIG_DIR, ./config,
junto al paquete y, por último, la copia embebida (cuando se ejecuta desde tracker_bundle.py).
"""

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping, Optional

MODE_SCRAPER = "scraper"
MODE_OFFICIAL = "official_feed"
MODE_LINK_ONLY = "link_only"
MODES = (MODE_SCRAPER, MODE_OFFICIAL, MODE_LINK_ONLY)
DEFAULT_DB_PATH = "data/prices.db"


@dataclass
class StoreConfig:
    """Configuración de una tienda: modo, URLs semilla por configuración y opciones propias."""

    key: str
    name: str
    implementation: str
    mode: str = MODE_SCRAPER
    enabled: bool = True
    pending: bool = False
    note: str = ""
    aliases: list[str] = field(default_factory=list)
    options: dict = field(default_factory=dict)
    seeds: dict[str, dict] = field(default_factory=dict)  # config_id -> {"products": [...], "listings": [...], "links": [...]}

    def seed_urls(self, config_id: str, kind: str) -> list[str]:
        """URLs semilla (products | listings | links) de una configuración; vacío si no hay."""
        return list(self.seeds.get(config_id, {}).get(kind, []))


@dataclass
class Settings:
    """Ajustes generales de ejecución."""

    time_budget_s: float = 480.0
    min_delay_s: float = 1.5
    db_path: str = DEFAULT_DB_PATH
    out_dir: str = "out"


@dataclass
class AppConfig:
    """Todo lo que lee la aplicación de los TOML."""

    catalog: Catalog
    stores: dict[str, StoreConfig]
    settings: Settings
    source: str = ""

    def store_by_name(self, name: str) -> Optional[StoreConfig]:
        """Tienda por su nombre limpio, clave o alias (sin distinguir mayúsculas)."""
        wanted = name.strip().lower()
        for store in self.stores.values():
            if wanted == store.key or wanted == store.name.lower() or wanted in (a.lower() for a in store.aliases):
                return store
        return None


def candidate_dirs(explicit: Optional[str]) -> list[Path]:
    """Carpetas donde buscar la configuración, por orden de prioridad."""
    dirs = [explicit, os.environ.get("TRACKER_CONFIG_DIR"), "config", str(Path(__file__).resolve().parent.parent / "config")]
    return [Path(d) for d in dirs if d]


def read_config_text(name: str, explicit_dir: Optional[str] = None) -> tuple[str, str]:
    """(texto, origen) de un archivo de configuración, o el embebido si no hay carpeta."""
    for folder in candidate_dirs(explicit_dir):
        path = folder / name
        if path.is_file():
            return path.read_text(encoding="utf-8"), str(path)
    if name in EMBEDDED_CONFIG:
        return EMBEDDED_CONFIG[name], "embebido:" + name
    raise FileNotFoundError("no se encuentra config/%s (usa --config-dir o TRACKER_CONFIG_DIR)" % name)


def _store_from_table(key: str, table: Mapping) -> StoreConfig:
    """Construye un StoreConfig desde [stores.<clave>]."""
    mode = str(table.get("mode", MODE_SCRAPER))
    if mode not in MODES:
        raise ValueError("modo desconocido %r en la tienda %s" % (mode, key))
    return StoreConfig(
        key=key, name=str(table["name"]), implementation=str(table.get("implementation", key)), mode=mode,
        enabled=bool(table.get("enabled", True)), pending=bool(table.get("pending", False)),
        note=str(table.get("note", "")), aliases=[str(a) for a in table.get("aliases", [])],
        options=dict(table.get("options", {})), seeds={k: dict(v) for k, v in table.get("seeds", {}).items()})


def settings_from_dict(table: Mapping, env: Mapping[str, str]) -> Settings:
    """Ajustes generales; las variables de entorno TRACKER_BUDGET_S y TRACKER_DB tienen prioridad."""
    base = Settings(time_budget_s=float(table.get("time_budget_s", 480)), min_delay_s=float(table.get("min_delay_s", 1.5)),
                    db_path=str(table.get("db_path", DEFAULT_DB_PATH)), out_dir=str(table.get("out_dir", "out")))
    if env.get("TRACKER_BUDGET_S"):
        base.time_budget_s = float(env["TRACKER_BUDGET_S"])
    if env.get("TRACKER_DB"):
        base.db_path = env["TRACKER_DB"]
    return base


def load_config(config_dir: Optional[str] = None, env: Optional[Mapping[str, str]] = None) -> AppConfig:
    """Carga catálogo, tiendas y ajustes."""
    env = os.environ if env is None else env
    products_text, source = read_config_text("products.toml", config_dir)
    stores_text, _ = read_config_text("stores.toml", config_dir)
    stores_data = tomllib.loads(stores_text)
    stores = {key: _store_from_table(key, table) for key, table in stores_data.get("stores", {}).items()}
    return AppConfig(catalog=catalog_from_dict(tomllib.loads(products_text)), stores=stores,
                     settings=settings_from_dict(stores_data.get("settings", {}), env), source=source)

# ====================================================================== tracker.pngchart
"""Gráficos de líneas en PNG sin dependencias (solo zlib y struct).

Existen porque Gmail, Outlook y la mayoría de clientes de correo NO muestran SVG en línea; un PNG incrustado (cid:) sí se ve.
El gráfico va sin texto (no hay tipografía sin librerías): los valores mínimo/máximo, las fechas y la leyenda de colores los
escribe el HTML alrededor de la imagen.
"""

import struct
import zlib
from typing import Sequence

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
WHITE, BORDER, GRID = (255, 255, 255), (208, 215, 222), (225, 228, 232)
ChartSeries = tuple[str, Sequence[tuple[int, float]]]      # (color "#rrggbb", [(día ordinal, precio)])


def hex_to_rgb(color: str) -> tuple[int, int, int]:
    """«#1a7f37» -> (26, 127, 55)."""
    text = color.lstrip("#")
    return int(text[0:2], 16), int(text[2:4], 16), int(text[4:6], 16)


class PngCanvas:
    """Lienzo RGB con las pocas primitivas que hacen falta: línea gruesa, punto, línea horizontal y borde."""

    def __init__(self, width: int, height: int, background: tuple[int, int, int] = WHITE) -> None:
        self.width, self.height = width, height
        self.pixels = bytearray(bytes(background) * (width * height))

    def put(self, x: int, y: int, color: tuple[int, int, int]) -> None:
        """Pinta un píxel (fuera del lienzo se ignora)."""
        if 0 <= x < self.width and 0 <= y < self.height:
            index = (y * self.width + x) * 3
            self.pixels[index:index + 3] = bytes(color)

    def disc(self, cx: float, cy: float, radius: float, color: tuple[int, int, int]) -> None:
        """Círculo relleno."""
        for y in range(int(cy - radius) - 1, int(cy + radius) + 2):
            for x in range(int(cx - radius) - 1, int(cx + radius) + 2):
                if (x - cx) ** 2 + (y - cy) ** 2 <= radius * radius:
                    self.put(x, y, color)

    def line(self, x0: float, y0: float, x1: float, y1: float, color: tuple[int, int, int], radius: float = 1.0) -> None:
        """Segmento grueso: discos a lo largo del trazo (suficiente para una serie diaria)."""
        steps = max(int(max(abs(x1 - x0), abs(y1 - y0))), 1)
        for step in range(steps + 1):
            fraction = step / steps
            self.disc(x0 + (x1 - x0) * fraction, y0 + (y1 - y0) * fraction, radius, color)

    def hline(self, y: int, x0: int, x1: int, color: tuple[int, int, int]) -> None:
        """Línea horizontal de 1 px."""
        for x in range(x0, x1 + 1):
            self.put(x, y, color)

    def border(self, color: tuple[int, int, int]) -> None:
        """Marco de 1 px."""
        for x in range(self.width):
            self.put(x, 0, color)
            self.put(x, self.height - 1, color)
        for y in range(self.height):
            self.put(0, y, color)
            self.put(self.width - 1, y, color)

    def to_png(self) -> bytes:
        """Codifica el lienzo como PNG (8 bits, RGB, sin entrelazado)."""
        stride = self.width * 3
        raw = b"".join(b"\x00" + bytes(self.pixels[y * stride:(y + 1) * stride]) for y in range(self.height))

        def chunk(kind: bytes, data: bytes) -> bytes:
            body = kind + data
            return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)

        header = struct.pack(">IIBBBBB", self.width, self.height, 8, 2, 0, 0, 0)
        return PNG_SIGNATURE + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b"")


def render_line_chart_png(series: Sequence[ChartSeries], first_day: int, last_day: int, width: int = 560, height: int = 190) -> bytes:
    """Gráfico de evolución: una línea con puntos por serie, rejilla en el mínimo y el máximo global.

    `first_day` y `last_day` son días ordinales (date.toordinal) y fijan el eje horizontal (p. ej. los últimos 30 días).
    """
    left, right, top, bottom = 12, 12, 14, 14
    prices = [price for _, points in series for _, price in points]
    low, high = min(prices), max(prices)
    span = (high - low) or 1.0
    days = max(last_day - first_day, 1)
    canvas = PngCanvas(width, height)
    canvas.border(BORDER)
    for price in (low, high):
        y = round(top + (1 - (price - low) / span) * (height - top - bottom))
        canvas.hline(y, left, width - right, GRID)
    for color, points in series:
        rgb = hex_to_rgb(color)
        coords = [(left + (day - first_day) / days * (width - left - right),
                   top + (1 - (price - low) / span) * (height - top - bottom)) for day, price in points]
        for (x0, y0), (x1, y1) in zip(coords, coords[1:]):
            canvas.line(x0, y0, x1, y1, rgb, 1.0)
        for x, y in coords:
            canvas.disc(x, y, 3.0, rgb)
    return canvas.to_png()

# ====================================================================== tracker.report
"""Informe: UN análisis, DOS salidas. HTML con tablas y SVG (para SMTP) y Markdown en lista (para tareas programadas).

El Markdown NO usa cursivas, guiones bajos de énfasis, líneas --- ni tablas. Separador: ➖➖➖➖➖➖➖➖➖➖➖➖➖➖.
Solo se muestran como «precio actual» lecturas verificadas de ESTA ejecución; lo demás va a «sin lectura» con su motivo.
"""

import datetime as dt
import html
import re
from dataclasses import dataclass, field
from typing import Optional

SEPARATOR = "➖➖➖➖➖➖➖➖➖➖➖➖➖➖"
SPARK = "▁▂▃▄▅▆▇█"
CONDITION_TITLES = {CONDITION_NEW: "Nuevos", CONDITION_USED: "Segunda mano"}
LINE_COLORS = {CONDITION_NEW: "#1f5fbf", CONDITION_USED: "#c25b00"}
CSS_TABLE = "border-collapse:collapse;width:100%;font-size:14px"
CSS_CELL = "border:1px solid #d0d7de;padding:6px 8px;text-align:left"
CSS_HEAD = CSS_CELL + ";background:#f3f5f7"


@dataclass
class Report:
    """Informe generado: asunto, HTML (con tablas y SVG) y Markdown (lista, sin tablas)."""

    subject: str
    html: str
    markdown: str
    run_date: str
    html_email: str = ""                                          # igual que html, pero con los gráficos como <img src="cid:...">
    images: dict[str, bytes] = field(default_factory=dict)       # cid -> PNG de cada gráfico (se adjuntan incrustados al enviar)


# ---------------------------------------------------------------------- formato
def eur(value: Optional[float]) -> str:
    """Euros al estilo belga: 1.339 € / 1.099,99 €."""
    if value is None:
        return "—"
    text = ("{:,.0f}" if float(value).is_integer() else "{:,.2f}").format(value)
    return text.replace(",", "X").replace(".", ",").replace("X", ".") + " €"


def signed_eur(value: float) -> str:
    """Importe con signo: +40 € / −40 €."""
    return ("+" if value > 0 else "−" if value < 0 else "±") + eur(abs(value))


def pct(value: Optional[float]) -> str:
    """Porcentaje con coma decimal y signo."""
    if value is None:
        return ""
    return ("+" if value > 0 else "−" if value < 0 else "±") + ("%.1f" % abs(value)).replace(".", ",") + " %"


def short_date(iso_day: str) -> str:
    """AAAA-MM-DD -> DD/MM/AAAA."""
    return dt.date.fromisoformat(iso_day).strftime("%d/%m/%Y") if iso_day else ""


def md_text(text: str) -> str:
    """Texto seguro para Markdown sin énfasis accidental (sin * ni _ ni tablas)."""
    return re.sub(r"\s+", " ", text.replace("*", "").replace("_", " ").replace("|", "/")).strip()


def variation_text(series: SeriesAnalysis) -> str:
    """Variación diaria legible, indicando la fecha del dato anterior; nunca inventa un anterior."""
    if series.previous_price is None or series.delta_eur is None:
        return "nueva oferta (sin lectura anterior)"
    if series.delta_eur == 0:
        return "sin cambios (vs %s)" % short_date(series.previous_date)
    return "%s (%s) vs %s" % (signed_eur(series.delta_eur), pct(series.delta_pct), short_date(series.previous_date))


def product_text(series: SeriesAnalysis, label: str) -> str:
    """Texto del producto: título de la tienda (o etiqueta del catálogo) más variante."""
    base = re.sub(r"\s+", " ", series.obs.title).strip() or label
    variant = series.obs.variant
    shown = base[:110].rstrip(" -·,")
    return shown + (" · " + variant if variant and variant.lower() not in base.lower() else "")


def _store_variant(series: SeriesAnalysis) -> str:
    """«Cash Converters Evere #123» si la serie tiene variante distintiva (artículo), si no solo la tienda."""
    variant = series.obs.variant
    return series.obs.store + (" " + variant if variant and variant != "AZERTY" else "")


def spec_label(catalog: Catalog, config_id: str) -> str:
    """Etiqueta legible de una configuración."""
    spec = catalog.get(config_id)
    return spec.display_name if spec else config_id


# ---------------------------------------------------------------------- gráfico
def sparkline(values: list[float]) -> str:
    """Mini gráfico de texto con ▁▂▃▄▅▆▇█."""
    low, high = min(values), max(values)
    if high == low:
        return SPARK[3] * len(values)
    return "".join(SPARK[round((v - low) / (high - low) * 7)] for v in values)


def chart_line(group: GroupAnalysis, label: str) -> str:
    """Línea de texto del gráfico de 30 días de un grupo (o aviso claro si hay menos de 2 días)."""
    name = "%s · %s" % (label, CONDITION_TITLES[group.condition])
    points = group.chart
    if len(points) < 2:
        return "%s: histórico insuficiente (%d día con lectura verificada; se necesitan al menos 2 para dibujar la evolución)" % (name, len(points))
    values = [p for _, p in points]
    change = values[-1] - values[0]
    return "%s: %s mín %s · máx %s · %s → %s (%s, %s) · %d días" % (
        name, sparkline(values), eur(min(values)), eur(max(values)), eur(values[0]), eur(values[-1]), signed_eur(change),
        pct(change / values[0] * 100), len(values))


def svg_chart(groups: list[GroupAnalysis], label: str, today: str, width: int = 560, height: int = 190) -> str:
    """SVG inline (stdlib) con una línea por condición (nuevo/segunda mano) de una configuración. Sin datos suficientes: aviso."""
    drawable = [g for g in groups if len(g.chart) >= 2]
    if not drawable:
        days = max((len(g.chart) for g in groups), default=0)
        return '<p style="color:#57606a">Evolución 30 días: histórico insuficiente (%d día con lectura verificada; hacen falta al menos 2).</p>' % days
    start = dt.date.fromisoformat(today) - dt.timedelta(days=30)
    values = [p for g in drawable for _, p in g.chart]
    low, high = min(values), max(values)
    span = (high - low) or 1.0
    left, right, top, bottom = 56, 12, 14, 28

    def x_of(day: str) -> float:
        return left + (dt.date.fromisoformat(day) - start).days / 30 * (width - left - right)

    def y_of(price: float) -> float:
        return top + (1 - (price - low) / span) * (height - top - bottom)

    parts = ['<svg xmlns="http://www.w3.org/2000/svg" width="%d" height="%d" viewBox="0 0 %d %d" role="img" aria-label="%s">'
             % (width, height, width, height, html.escape("Evolución 30 días " + label)),
             '<rect width="100%%" height="100%%" fill="#ffffff" stroke="#d0d7de"/>']
    for price in (low, high):
        parts.append('<line x1="%d" x2="%d" y1="%.1f" y2="%.1f" stroke="#e1e4e8"/><text x="%d" y="%.1f" font-size="11" text-anchor="end" '
                     'fill="#57606a">%s</text>' % (left, width - right, y_of(price), y_of(price), left - 4, y_of(price) + 4, html.escape(eur(price))))
    parts.append('<text x="%d" y="%d" font-size="11" fill="#57606a">%s</text><text x="%d" y="%d" font-size="11" text-anchor="end" '
                 'fill="#57606a">%s</text>' % (left, height - 8, short_date(start.isoformat()), width - right, height - 8, short_date(today)))
    for index, group in enumerate(drawable):
        color = LINE_COLORS[group.condition]
        pts = " ".join("%.1f,%.1f" % (x_of(d), y_of(p)) for d, p in group.chart)
        parts.append('<polyline fill="none" stroke="%s" stroke-width="2" points="%s"/>' % (color, pts))
        parts.extend('<circle cx="%.1f" cy="%.1f" r="3" fill="%s"/>' % (x_of(d), y_of(p), color) for d, p in group.chart)
        parts.append('<text x="%d" y="%d" font-size="12" fill="%s">%s</text>' % (left + 8 + index * 130, top + 12, color,
                                                                                 html.escape(CONDITION_TITLES[group.condition])))
    parts.append("</svg>")
    return "".join(parts)


def chart_png(groups: list[GroupAnalysis], today: str) -> Optional[bytes]:
    """El mismo gráfico que svg_chart pero en PNG (para el correo). None si no hay al menos 2 días de histórico."""
    drawable = [g for g in groups if len(g.chart) >= 2]
    if not drawable:
        return None
    last = dt.date.fromisoformat(today)
    series = [(LINE_COLORS[g.condition], [(dt.date.fromisoformat(d).toordinal(), p) for d, p in g.chart]) for g in drawable]
    return render_line_chart_png(series, (last - dt.timedelta(days=30)).toordinal(), last.toordinal())


def _email_chart_html(groups: list[GroupAnalysis], label: str, today: str, cid: str, images: dict[str, bytes]) -> str:
    """Bloque HTML de un gráfico en el correo: <img cid> + leyenda de colores y rango (el PNG no lleva texto)."""
    png = chart_png(groups, today)
    if png is None:
        return svg_chart(groups, label, today)                  # solo el aviso «histórico insuficiente»
    images[cid] = png
    drawable = [g for g in groups if len(g.chart) >= 2]
    values = [p for g in drawable for _, p in g.chart]
    legend = " &nbsp; ".join('<span style="color:%s">&#9632; %s</span>' % (LINE_COLORS[g.condition], h(CONDITION_TITLES[g.condition])) for g in drawable)
    start = dt.date.fromisoformat(today) - dt.timedelta(days=30)
    return ('<img src="cid:%s" width="560" height="190" alt="%s" style="display:block;border:0">'
            '<p style="font-size:12px;color:#57606a;margin:4px 0">%s &nbsp;·&nbsp; máx %s · mín %s &nbsp;·&nbsp; %s → %s</p>'
            % (cid, h("Evolución 30 días " + label), legend, h(eur(max(values))), h(eur(min(values))),
               h(short_date(start.isoformat())), h(short_date(today))))


# ---------------------------------------------------------------------- piezas comunes
def best_lines(analysis: Analysis, catalog: Catalog) -> list[tuple[str, GroupAnalysis]]:
    """(texto, grupo) con el mejor precio de cada configuración y condición."""
    out = []
    for group in analysis.groups:
        label = "%s · %s" % (spec_label(catalog, group.config_id), CONDITION_TITLES[group.condition])
        out.append((label, group))
    return out


def best_text(group: GroupAnalysis) -> str:
    """«1.299 € en MediaMarkt (−40 € vs 29/12)» o el aviso de que no hay lectura verificada hoy."""
    if group.best is None or group.best.price is None:
        return "sin lectura verificada hoy"
    text = "%s en %s" % (eur(group.best.price), group.best.obs.store)
    if group.best_delta_eur is not None and group.previous_best_price is not None:
        text += " (mejor precio %s vs %s: %s)" % ("anterior " + eur(group.previous_best_price), short_date(group.previous_best_date),
                                                  "sin cambios" if group.best_delta_eur == 0 else signed_eur(group.best_delta_eur))
    else:
        text += " (sin día anterior para comparar)"
    return text


def overall_text(analysis: Analysis) -> str:
    """Variación general frente al día anterior (media de las series comparables)."""
    if analysis.overall_pct is None:
        return "sin día anterior con lectura verificada: no hay variación que comparar todavía"
    c = analysis.counts
    return "media %s en las series comparables (%d bajaron, %d subieron, %d sin cambios; anterior: %s)" % (
        pct(analysis.overall_pct), c["bajo"], c["subio"], c["sin_cambios"], short_date(analysis.previous_run_date))


def products_consulted(analysis: Analysis) -> int:
    """Número de configuraciones distintas consultadas."""
    return len({g.config_id for g in analysis.groups})


def store_counts(analysis: Analysis) -> tuple[int, int]:
    """(tiendas que respondieron bien, tiendas consultadas)."""
    queried = analysis.stores_queried
    return sum(1 for s in queried if s.responded), len(queried)


def evolution_buckets(analysis: Analysis) -> list[tuple[str, list[SeriesAnalysis]]]:
    """Series agrupadas por tipo de evolución, en el orden del informe."""
    names = [(LABEL_DOWN, "Han bajado de precio"), (LABEL_UP, "Han subido de precio"), (LABEL_SAME, "Sin cambios"),
             (LABEL_NEW, "Nuevas ofertas"), (LABEL_GONE, "Desaparecidos"), (LABEL_NO_STOCK, "Sin stock")]
    all_series = [s for g in analysis.groups for s in g.series]
    return [(title, [s for s in all_series if s.label == label]) for label, title in names]


def warnings_for(analysis: Analysis) -> list[str]:
    """Avisos de calidad: precios anormales descartados como mejor precio e histórico escaso."""
    items = [("PRECIO ANORMAL no usado como mejor precio ni oportunidad: %s %s %s (%s)" % (
        s.obs.store, s.obs.variant, eur(s.obs.price_eur), s.obs.note[-120:])) for g in analysis.groups for s in g.series
        if s.label == LABEL_SUSPICIOUS]
    if analysis.history_days < 2:
        items.append("Histórico insuficiente (%d día con lectura verificada): variaciones y gráfico aparecerán cuando haya datos de al menos 2 días." % analysis.history_days)
    return items


def no_reading_rows(analysis: Analysis, run_obs: list[Observation]) -> list[tuple[StoreStatus, list[str]]]:
    """Tiendas sin lectura verificada hoy, con su motivo y enlaces (las «solo enlace» no llevan precio)."""
    rows = []
    for status in analysis.stores:
        if status.mode != STATUS_LINK_ONLY and status.responded:
            continue
        links = list(dict.fromkeys(o.url for o in run_obs if o.store == status.store and o.url and not o.has_verified_price))
        rows.append((status, links))
    return rows


# ---------------------------------------------------------------------- Markdown
def render_markdown(analysis: Analysis, catalog: Catalog, run_obs: list[Observation]) -> str:
    """Informe en Markdown sin tablas, cursivas ni guiones bajos de énfasis."""
    ok, queried = store_counts(analysis)
    lines = ["# Precios MacBook · %s" % short_date(analysis.run_date), SEPARATOR, "## A) Resumen general",
             "• **Fecha del informe:** %s (hora de Bélgica)" % short_date(analysis.run_date),
             "• **Configuraciones consultadas:** %d" % products_consulted(analysis),
             "• **Tiendas que respondieron bien:** %d de %d consultadas" % (ok, queried)]
    for label, group in best_lines(analysis, catalog):
        lines.append("• **Mejor precio · %s:** %s" % (md_text(label), best_text(group)))
    lines.append("• **Variación general frente al día anterior:** " + overall_text(analysis))
    lines += ["⚠️ " + md_text(w) for w in warnings_for(analysis)]
    lines += [SEPARATOR, "## B) Comparativa por configuración"] + _md_comparison(analysis, catalog)
    lines += [SEPARATOR, "## C) Evolución de precios"] + _md_evolution(analysis, catalog)
    lines += [SEPARATOR, "## D) Mejores oportunidades"] + _md_opportunities(analysis, catalog)
    lines += [SEPARATOR, "## E) Evolución 30 días"] + ["• " + md_text(chart_line(g, spec_label(catalog, g.config_id))) for g in analysis.groups]
    lines += [SEPARATOR, "## F) Tiendas sin lectura hoy"] + _md_no_reading(analysis, run_obs)
    return "\n".join(lines) + "\n"


def _md_comparison(analysis: Analysis, catalog: Catalog) -> list[str]:
    """Una lista de una línea por tienda, de menor a mayor precio, separando nuevos y segunda mano."""
    lines: list[str] = []
    for condition in (CONDITION_NEW, CONDITION_USED):
        lines.append("### %s" % CONDITION_TITLES[condition])
        groups = analysis.groups_for(condition)
        if not groups:
            lines.append("• Sin lecturas")
        for group in groups:
            label = spec_label(catalog, group.config_id)
            lines.append("**%s**" % md_text(label))
            rows = group.priced()
            lines += ["• **%s** · %s · **%s** · %s [ficha](%s)" % (md_text(s.obs.store), md_text(product_text(s, label)), eur(s.price),
                                                                  variation_text(s), s.obs.url) for s in rows] or ["• Sin precio verificado hoy"]
    return lines


def _md_evolution(analysis: Analysis, catalog: Catalog) -> list[str]:
    """Bajaron / subieron / sin cambios / nuevas ofertas / desaparecidos."""
    lines: list[str] = []
    for title, items in evolution_buckets(analysis):
        lines.append("**%s (%d)**" % (title, len(items)))
        for s in items:
            cond = CONDITION_TITLES[s.obs.condition]
            price = eur(s.price) if s.price is not None else "—"
            lines.append("• %s · %s · %s · %s · %s" % (md_text(_store_variant(s)), md_text(spec_label(catalog, s.obs.config_id)), cond, price,
                                                       variation_text(s) if s.label not in (LABEL_GONE, LABEL_NO_STOCK) else md_text(s.reason)))
    return lines


def _opportunity_sentence(opp: Opportunity) -> str:
    """Ahorro de una oportunidad en una frase."""
    parts = []
    if opp.saving_vs_previous > 0:
        parts.append("ahorras %s (%s) frente al precio anterior (%s)" % (eur(opp.saving_vs_previous), pct(-opp.saving_vs_previous_pct).lstrip("+"),
                                                                       eur(opp.series.previous_price)))
    if opp.saving_vs_avg30 > 0:
        parts.append("%s por debajo de la media de 30 días" % eur(opp.saving_vs_avg30))
    return "; ".join(parts)


def _md_opportunities(analysis: Analysis, catalog: Catalog) -> list[str]:
    """Oportunidades separadas por condición."""
    lines: list[str] = []
    for condition in (CONDITION_NEW, CONDITION_USED):
        lines.append("### %s" % CONDITION_TITLES[condition])
        found = [o for g in analysis.groups_for(condition) for o in g.opportunities]
        found.sort(key=lambda o: o.best_saving, reverse=True)
        if not found:
            lines.append("• Sin oportunidades verificadas todavía (hace falta histórico con bajadas de precio)")
        for opp in found[:5]:
            s = opp.series
            lines.append("• **%s** %s · %s · **%s** · %s [ver ficha](%s)" % (md_text(s.obs.store), md_text(s.obs.variant), md_text(spec_label(catalog, s.obs.config_id)),
                                                                             eur(s.price), _opportunity_sentence(opp), s.obs.url))
    return lines


def _md_no_reading(analysis: Analysis, run_obs: list[Observation]) -> list[str]:
    """Tiendas sin lectura, con motivo y enlaces."""
    lines = []
    for status, links in no_reading_rows(analysis, run_obs):
        shown = " ".join("[enlace %d](%s)" % (i + 1, u) for i, u in enumerate(links[:8]))
        lines.append("• **%s** · %s %s" % (md_text(status.store), md_text(status.reason), shown))
    return lines or ["• Todas las tiendas consultadas respondieron"]


# ---------------------------------------------------------------------- HTML
def h(text: object) -> str:
    """Escapa texto para HTML."""
    return html.escape(str(text))


def _html_table(headers: list[str], rows: list[list[str]]) -> str:
    """Tabla HTML con estilos en línea (los clientes de correo ignoran las hojas de estilo externas)."""
    head = "".join('<th style="%s">%s</th>' % (CSS_HEAD, hd) for hd in headers)
    body = "".join("<tr>%s</tr>" % "".join('<td style="%s">%s</td>' % (CSS_CELL, cell) for cell in row) for row in rows)
    return '<table style="%s"><tr>%s</tr>%s</table>' % (CSS_TABLE, head, body)


def _html_comparison(analysis: Analysis, catalog: Catalog) -> str:
    """Tablas Tienda | Producto | Precio actual | Variación diaria, por configuración y condición."""
    out = []
    for condition in (CONDITION_NEW, CONDITION_USED):
        out.append("<h3>%s</h3>" % CONDITION_TITLES[condition])
        for group in analysis.groups_for(condition):
            label = spec_label(catalog, group.config_id)
            rows = [[h(s.obs.store), '<a href="%s">%s</a>' % (h(s.obs.url), h(product_text(s, label))), "<b>%s</b>" % h(eur(s.price)),
                     h(variation_text(s))] for s in group.priced()]
            out.append("<h4>%s</h4>" % h(label))
            out.append(_html_table(["Tienda", "Producto", "Precio actual", "Variación diaria"], rows) if rows else "<p>Sin precio verificado hoy.</p>")
    return "".join(out)


def _html_evolution(analysis: Analysis, catalog: Catalog) -> str:
    """Listas de evolución (bajaron, subieron, sin cambios, nuevas, desaparecidos/sin stock)."""
    out = []
    for title, items in evolution_buckets(analysis):
        out.append("<h4>%s (%d)</h4>" % (h(title), len(items)))
        if items:
            out.append("<ul>%s</ul>" % "".join("<li>%s · %s · %s · %s · %s</li>" % (
                h(_store_variant(s)), h(spec_label(catalog, s.obs.config_id)), h(CONDITION_TITLES[s.obs.condition]),
                h(eur(s.price) if s.price is not None else "—"),
                h(variation_text(s) if s.label not in (LABEL_GONE, LABEL_NO_STOCK) else s.reason)) for s in items))
    return "".join(out)


def _html_opportunities(analysis: Analysis, catalog: Catalog) -> str:
    """Oportunidades por condición, con enlace a la ficha."""
    out = []
    for condition in (CONDITION_NEW, CONDITION_USED):
        out.append("<h3>%s</h3>" % CONDITION_TITLES[condition])
        found = sorted((o for g in analysis.groups_for(condition) for o in g.opportunities), key=lambda o: o.best_saving, reverse=True)
        if not found:
            out.append("<p>Sin oportunidades verificadas todavía (hace falta histórico con bajadas de precio).</p>")
            continue
        rows = [[h(o.series.obs.store + (" " + o.series.obs.variant if o.series.obs.variant else "")), h(spec_label(catalog, o.series.obs.config_id)),
                 "<b>%s</b>" % h(eur(o.series.price)), h(_opportunity_sentence(o)), '<a href="%s">ficha</a>' % h(o.series.obs.url)] for o in found[:5]]
        out.append(_html_table(["Tienda", "Producto", "Precio", "Ahorro", "Enlace"], rows))
    return "".join(out)


def _html_no_reading(analysis: Analysis, run_obs: list[Observation]) -> str:
    """Tabla de tiendas sin lectura hoy."""
    rows = []
    for status, links in no_reading_rows(analysis, run_obs):
        shown = " ".join('<a href="%s">enlace %d</a>' % (h(u), i + 1) for i, u in enumerate(links[:8]))
        rows.append([h(status.store), h(status.reason), shown])
    return _html_table(["Tienda", "Motivo", "Enlaces"], rows) if rows else "<p>Todas las tiendas consultadas respondieron.</p>"


def render_html(analysis: Analysis, catalog: Catalog, run_obs: list[Observation], images: Optional[dict[str, bytes]] = None) -> str:
    """Informe en HTML con tablas. Gráficos SVG en línea; si se pasa `images`, PNG por cid (correo) y se rellena ese diccionario."""
    ok, queried = store_counts(analysis)
    summary = "".join("<li><b>Mejor precio · %s:</b> %s</li>" % (h(label), h(best_text(g))) for label, g in best_lines(analysis, catalog))
    warn = "".join('<p style="color:#9a3412">⚠️ %s</p>' % h(w) for w in warnings_for(analysis))
    def chart_block(cid: str) -> str:
        groups, label = [g for g in analysis.groups if g.config_id == cid], spec_label(catalog, cid)
        if images is None:
            return svg_chart(groups, label, analysis.run_date)
        return _email_chart_html(groups, label, analysis.run_date, "chart-" + cid, images)

    charts = "".join("<h4>%s</h4>%s<p style=\"color:#57606a\">%s</p>" % (
        h(spec_label(catalog, cid)), chart_block(cid),
        h("; ".join(chart_line(g, spec_label(catalog, cid)) for g in analysis.groups if g.config_id == cid and len(g.chart) >= 2)))
        for cid in dict.fromkeys(g.config_id for g in analysis.groups))
    return ('<html><body style="font-family:Arial,Helvetica,sans-serif;color:#1f2328;max-width:760px"><h2>Precios MacBook · %s</h2>'
            "<h3>A) Resumen general</h3><ul><li><b>Fecha del informe:</b> %s (hora de Bélgica)</li><li><b>Configuraciones consultadas:</b> %d</li>"
            "<li><b>Tiendas que respondieron bien:</b> %d de %d consultadas</li>%s<li><b>Variación general frente al día anterior:</b> %s</li></ul>%s"
            "<h3>B) Comparativa por configuración</h3>%s<h3>C) Evolución de precios</h3>%s<h3>D) Mejores oportunidades</h3>%s"
            "<h3>E) Evolución 30 días</h3>%s<h3>F) Tiendas sin lectura hoy</h3>%s"
            '<p style="color:#57606a;font-size:12px">Solo se muestran como precio actual lecturas verificadas en esta ejecución. '
            "Uso personal y no comercial.</p></body></html>") % (
        h(short_date(analysis.run_date)), h(short_date(analysis.run_date)), products_consulted(analysis), ok, queried, summary,
        h(overall_text(analysis)), warn, _html_comparison(analysis, catalog), _html_evolution(analysis, catalog),
        _html_opportunities(analysis, catalog), charts, _html_no_reading(analysis, run_obs))


def build_report(analysis: Analysis, catalog: Catalog, run_obs: list[Observation]) -> Report:
    """Genera el informe completo (asunto, HTML y Markdown) a partir del mismo análisis."""
    bests = ["%s %s" % (spec_label(catalog, g.config_id).split(" · ")[0].replace("MacBook ", ""), eur(g.best.price))
             for g in analysis.groups if g.condition == CONDITION_NEW and g.best and g.best.price is not None]
    subject = "Precios MacBook %s%s" % (short_date(analysis.run_date), (" · mejor nuevo: " + "; ".join(bests)) if bests else " · sin lecturas nuevas verificadas")
    images: dict[str, bytes] = {}
    html_email = render_html(analysis, catalog, run_obs, images)
    return Report(subject, render_html(analysis, catalog, run_obs), render_markdown(analysis, catalog, run_obs), analysis.run_date,
                  html_email, images)

# ====================================================================== tracker.mailer
"""Envío del informe por SMTP (multipart texto + HTML) con credenciales SOLO en variables de entorno.

Variables: SMTP_HOST, SMTP_PORT, SMTP_USER, SMTP_PASSWORD, MAIL_FROM, MAIL_TO, SMTP_STARTTLS.
Si faltan o el envío falla, NO se rompe el pipeline: el informe se guarda en out/informe-AAAA-MM-DD.{html,md}.
"""

import logging
import smtplib
from dataclasses import dataclass, field
from email.message import EmailMessage
from pathlib import Path
from typing import Callable, Mapping, Optional

LOG_tracker_mailer = logging.getLogger("tracker.mailer")
TRUE_WORDS = ("1", "true", "yes", "si", "sí", "on")


@dataclass
class MailSettings:
    """Ajustes SMTP leídos del entorno."""

    host: str
    port: int
    user: str
    password: str
    sender: str
    recipients: list[str]
    starttls: bool = True


@dataclass
class DeliveryResult:
    """Qué pasó con la entrega del informe."""

    sent: bool = False
    saved_paths: list[str] = field(default_factory=list)
    error: str = ""


def missing_settings(env: Mapping[str, str]) -> list[str]:
    """Variables imprescindibles que faltan (SMTP_HOST y MAIL_TO)."""
    return [name for name in ("SMTP_HOST", "MAIL_TO") if not env.get(name)]


def settings_from_env(env: Mapping[str, str]) -> Optional[MailSettings]:
    """Ajustes SMTP desde el entorno, o None si faltan los imprescindibles."""
    if missing_settings(env):
        return None
    recipients = [r.strip() for r in env["MAIL_TO"].replace(";", ",").split(",") if r.strip()]
    user = env.get("SMTP_USER", "")
    return MailSettings(host=env["SMTP_HOST"], port=int(env.get("SMTP_PORT") or 587), user=user,
                        password=env.get("SMTP_PASSWORD", ""), sender=env.get("MAIL_FROM") or user or "macbook-tracker@localhost",
                        recipients=recipients, starttls=env.get("SMTP_STARTTLS", "1").strip().lower() in TRUE_WORDS)


def build_message(report: Report, settings: MailSettings) -> EmailMessage:
    """Mensaje multipart/alternative: texto (Markdown) + HTML."""
    message = EmailMessage()
    message["Subject"], message["From"], message["To"] = report.subject, settings.sender, ", ".join(settings.recipients)
    message.set_content(report.markdown)
    if report.html_email and report.images:         # HTML con los gráficos PNG incrustados (cid): multipart/related
        message.add_alternative(report.html_email, subtype="html")
        html_part = message.get_payload()[-1]
        for cid, png in report.images.items():
            html_part.add_related(png, "image", "png", cid="<%s>" % cid, filename=cid + ".png")
    else:
        message.add_alternative(report.html, subtype="html")
    return message


def send_message(message: EmailMessage, settings: MailSettings, smtp_factory: Callable[..., smtplib.SMTP] = smtplib.SMTP) -> None:
    """Conecta, autentica (si hay usuario) y envía. Lanza la excepción de smtplib si algo falla."""
    if settings.port == 465:
        client = smtplib.SMTP_SSL(settings.host, settings.port, timeout=30)
    else:
        client = smtp_factory(settings.host, settings.port, timeout=30)
    with client:
        if settings.port != 465 and settings.starttls:
            client.starttls()
        if settings.user:
            client.login(settings.user, settings.password)
        client.send_message(message)


def save_report(report: Report, out_dir: str) -> list[str]:
    """Guarda el informe como out/informe-AAAA-MM-DD.html y .md."""
    folder = Path(out_dir)
    folder.mkdir(parents=True, exist_ok=True)
    paths = []
    for suffix, content in (("html", report.html), ("md", report.markdown)):
        path = folder / ("informe-%s.%s" % (report.run_date, suffix))
        path.write_text(content, encoding="utf-8")
        paths.append(str(path))
    return paths


def deliver(report: Report, env: Mapping[str, str], out_dir: str, send: bool = True,
            smtp_factory: Callable[..., smtplib.SMTP] = smtplib.SMTP) -> DeliveryResult:
    """Guarda el informe y, si hay credenciales y `send`, lo envía. Nunca lanza: devuelve el error en el resultado."""
    result = DeliveryResult(saved_paths=save_report(report, out_dir))
    if not send:
        return result
    settings = settings_from_env(env)
    if settings is None:
        result.error = "faltan variables de entorno SMTP (%s): informe guardado, no enviado" % ", ".join(missing_settings(env))
        LOG_tracker_mailer.warning(result.error)
        return result
    try:
        send_message(build_message(report, settings), settings, smtp_factory)
        result.sent = True
        LOG_tracker_mailer.info("informe enviado a %s", ", ".join(settings.recipients))
    except Exception as exc:  # smtplib, red, autenticación...
        result.error = "fallo al enviar el correo (%s: %s): informe guardado en %s" % (type(exc).__name__, exc, result.saved_paths[0])
        LOG_tracker_mailer.error(result.error)
    return result


def build_test_report() -> Report:
    """Informe mínimo con los tres elementos que hay que validar en un cliente real: tabla, enlace y gráfico PNG."""

    png = render_line_chart_png([("#1f5fbf", [(1, 1429), (2, 1399), (3, 1339)]), ("#c25b00", [(1, 1299), (2, 1299), (3, 1099)])], 1, 3)
    table = ('<table style="border-collapse:collapse"><tr><th style="border:1px solid #d0d7de;padding:6px">Tienda</th>'
             '<th style="border:1px solid #d0d7de;padding:6px">Precio actual</th></tr><tr><td style="border:1px solid #d0d7de;padding:6px">'
             '<a href="https://www.coolblue.be/">Coolblue</a></td><td style="border:1px solid #d0d7de;padding:6px">1.339 €</td></tr></table>')
    body = "<html><body><h2>Prueba de correo del seguimiento de precios</h2>%s<p>Gráfico PNG incrustado:</p>" \
           '<img src="cid:chart-prueba" width="560" height="190" alt="gráfico de prueba"></body></html>' % table
    return Report("Prueba de correo · seguimiento de precios MacBook", body, "Prueba de correo del seguimiento de precios.\nCoolblue 1.339 €",
                  "2026-12-30", body, {"chart-prueba": png})


def send_test_mail(env: Mapping[str, str], smtp_factory: Callable[..., smtplib.SMTP] = smtplib.SMTP) -> tuple[bool, str]:
    """Envía el correo de prueba con las variables SMTP_* / MAIL_TO. -> (enviado, detalle)."""
    settings = settings_from_env(env)
    if settings is None:
        return False, "faltan variables de entorno SMTP (%s)" % ", ".join(missing_settings(env))
    try:
        send_message(build_message(build_test_report(), settings), settings, smtp_factory)
    except Exception as exc:
        return False, "fallo al enviar (%s: %s)" % (type(exc).__name__, exc)
    return True, "correo de prueba enviado a %s" % ", ".join(settings.recipients)

# ====================================================================== tracker.net.robots
"""Analizador de robots.txt con comodines (* y $). Regla más larga gana; en empate, Allow.

IMPORTANTE: robots.txt es solo un mínimo técnico, NO una autorización (ver NOTAS_CONDICIONES.md).
"""

import re
from dataclasses import dataclass, field
from typing import Optional

USER_AGENT = "MacBookPriceTracker/1.0 (uso personal, bajo volumen, no comercial)"
_LINE_RE = re.compile(r"(?i)\s*(user-agent|allow|disallow|crawl-delay)\s*:\s*(.*)$")


@dataclass
class RobotsGroup:
    """Un grupo de robots.txt: uno o varios User-agent consecutivos y sus reglas."""

    agents: list[str] = field(default_factory=list)
    rules: list[tuple[str, str]] = field(default_factory=list)  # ("allow"|"disallow", patrón)
    delay: Optional[str] = None


@dataclass(frozen=True)
class RobotsDecision:
    """Resultado de consultar una ruta: permitido, regla que decide y Crawl-delay aplicable."""

    allowed: bool
    rule: Optional[str]
    crawl_delay: Optional[float]


def parse_robots(text: str) -> list[RobotsGroup]:
    """Agrupa las líneas: los User-agent CONSECUTIVOS comparten grupo; una regla cierra la cabecera del grupo."""
    groups: list[RobotsGroup] = []
    current: Optional[RobotsGroup] = None
    last_was_agent = False
    for raw in text.splitlines():
        match = _LINE_RE.match(raw.split("#", 1)[0])
        if not match:
            continue
        key, value = match.group(1).lower(), match.group(2).strip()
        if key == "user-agent":
            if current is None or not last_was_agent:
                current = RobotsGroup()
                groups.append(current)
            current.agents.append(value.lower())
            last_was_agent = True
            continue
        last_was_agent = False
        if current is None:
            continue
        if key == "crawl-delay":
            current.delay = value
        else:
            current.rules.append((key, value))
    return groups


def _pattern_regex(pattern: str) -> "re.Pattern[str]":
    """Convierte un patrón de robots.txt (con * y $ final) en expresión regular anclada al inicio."""
    escaped = re.escape(pattern).replace(r"\*", ".*")
    if escaped.endswith(r"\$"):
        escaped = escaped[:-2] + "$"
    return re.compile(escaped)


def _applicable_groups(groups: list[RobotsGroup], token: str) -> list[RobotsGroup]:
    """Grupos que nombran a nuestro agente; si no hay ninguno, los del comodín *."""
    specific = [g for g in groups if any(a != "*" and a in token for a in g.agents)]
    return specific or [g for g in groups if "*" in g.agents]


def decide(groups: list[RobotsGroup], path: str, token: str = USER_AGENT) -> RobotsDecision:
    """¿Se puede pedir `path` (ruta + consulta)? La regla más larga gana; en empate, Allow."""
    selected = _applicable_groups(groups, token.lower())
    best_len, allowed, best_rule = -1, True, None
    for group in selected:
        for kind, pattern in group.rules:
            if not pattern or not _pattern_regex(pattern).match(path):
                continue
            if len(pattern) > best_len or (len(pattern) == best_len and kind == "allow"):
                best_len, allowed, best_rule = len(pattern), kind == "allow", pattern
    delay: Optional[float] = None
    for group in selected:
        if group.delay:
            try:
                delay = float(group.delay)
            except ValueError:
                delay = None
            break
    return RobotsDecision(allowed, best_rule, delay)

# ====================================================================== tracker.timeutil
"""Utilidades de fecha y hora: UTC y hora local de Bélgica (Europe/Brussels)."""

import datetime as dt

BRUSSELS_TZ_NAME = "Europe/Brussels"
ISO_UTC = "%Y-%m-%dT%H:%M:%SZ"


def utc_now() -> dt.datetime:
    """Devuelve la hora actual en UTC (con zona horaria)."""
    return dt.datetime.now(dt.timezone.utc)


def format_utc(moment: dt.datetime) -> str:
    """Formatea un instante como ISO 8601 UTC con sufijo Z."""
    return moment.astimezone(dt.timezone.utc).strftime(ISO_UTC)


def parse_utc(text: str) -> dt.datetime:
    """Interpreta una cadena ISO UTC (con o sin Z) y devuelve un datetime con zona UTC."""
    clean = text.strip().replace("Z", "+00:00")
    moment = dt.datetime.fromisoformat(clean)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=dt.timezone.utc)
    return moment.astimezone(dt.timezone.utc)


def _last_sunday(year: int, month: int) -> dt.date:
    """Último domingo del mes dado."""
    day = dt.date(year + (month == 12), month % 12 + 1, 1) - dt.timedelta(days=1)
    return day - dt.timedelta(days=(day.weekday() + 1) % 7)


def _eu_summer_time(moment_utc: dt.datetime) -> bool:
    """Regla UE del horario de verano: del último domingo de marzo al último de octubre, 01:00 UTC."""
    year = moment_utc.year
    start = dt.datetime.combine(_last_sunday(year, 3), dt.time(1), dt.timezone.utc)
    end = dt.datetime.combine(_last_sunday(year, 10), dt.time(1), dt.timezone.utc)
    return start <= moment_utc < end


def to_brussels(moment: dt.datetime) -> dt.datetime:
    """Convierte un instante a la hora de Bélgica. Usa zoneinfo si hay tzdata y, si no, la regla UE."""
    moment = moment.astimezone(dt.timezone.utc)
    try:
        from zoneinfo import ZoneInfo

        return moment.astimezone(ZoneInfo(BRUSSELS_TZ_NAME))
    except Exception:  # sin base de datos de zonas horarias (entornos mínimos)
        offset = 2 if _eu_summer_time(moment) else 1
        return moment.astimezone(dt.timezone(dt.timedelta(hours=offset)))


def format_local(moment: dt.datetime) -> str:
    """Hora de Bélgica en formato ISO con desfase (por ejemplo 2026-12-30T08:00:00+01:00)."""
    return to_brussels(moment).replace(microsecond=0).isoformat()


def local_date(utc_text: str) -> str:
    """Fecha (AAAA-MM-DD) en Bélgica de un instante UTC en texto ISO."""
    return to_brussels(parse_utc(utc_text)).date().isoformat()

# ====================================================================== tracker.net.http
"""Cliente HTTP respetuoso: User-Agent honesto, robots.txt, pausas, circuito por sitio y registro.

Reglas (ver NOTAS_CONDICIONES.md): nunca se suplanta un navegador; ante un reto anti-bot,
mantenimiento o corte de red se registra y se CORTA ese sitio en la ejecución, sin reintentos.
"""

import logging
import re
import subprocess
import time
from dataclasses import dataclass
from typing import Callable, Optional
from urllib.parse import urlparse

LOG_tracker_net_http = logging.getLogger("tracker.http")
DEFAULT_DELAY_S = 1.5
DEFAULT_BUDGET_S = 480.0
ACCEPT_LANGUAGE = "fr-BE,fr;q=0.9"

# (código HTTP, cuerpo, error de transporte). 0 + error = fallo de red/TLS/proxy.
RawFetch = tuple[int, str, str]
Fetcher = Callable[[str, int], RawFetch]

_MAINTENANCE_RE = re.compile(r"temporairement indisponible|even niet bereikbaar|maintenance")
_CHALLENGE_RE = re.compile(r"captcha-delivery|enable js and disable|not a robot|validatecaptcha|awswaf|access denied|establishing a secure connection")


def curl_fetch(url: str, timeout_s: int = 30) -> RawFetch:
    """Una sola petición con curl (TLS verificado, redirecciones, UA honesto). Sin cabeceras falsas."""
    command = ["curl", "-sL", "-m", str(timeout_s), "-A", USER_AGENT, "-H", "Accept-Language: " + ACCEPT_LANGUAGE,
               "-w", "\n%{http_code}", url]
    try:
        result = subprocess.run(command, capture_output=True, timeout=timeout_s + 10)
    except Exception as exc:  # curl ausente, tiempo agotado...
        return 0, "", "curl falló: %s" % exc
    output = result.stdout.decode("utf-8", "replace")
    body, _, code = output.rpartition("\n")
    if result.returncode != 0 or not code.strip().isdigit() or code == "000":
        return 0, "", "curl rc=%s (red/TLS/proxy)" % result.returncode
    return int(code), body, ""


def classify_response(code: int, body: str, error: str = "") -> Optional[tuple[str, str]]:
    """Detecta error de red, mantenimiento o reto anti-bot. -> (estado, motivo), o None si la página parece normal."""
    if error:
        return STATUS_ERROR, error
    low = body.lower()
    if _MAINTENANCE_RE.search(low) and (code >= 500 or len(body) < 12000):
        return STATUS_MAINTENANCE, ("HTTP %d con página de mantenimiento servida desde este entorno "
                                    "(puede verse distinto en otro equipo/red)" % code)
    if code in (202, 403, 429) or _CHALLENGE_RE.search(low):
        return STATUS_BLOCKED, "HTTP %d + reto anti-bot/WAF (no se intenta superar)" % code
    if code >= 400:
        return STATUS_ERROR, "HTTP %d" % code
    return None


@dataclass
class Response:
    """Resultado de una petición: el cuerpo solo es utilizable si outcome == ok y HTTP 200."""

    code: int
    body: str
    error: str
    outcome: str

    @property
    def ok(self) -> bool:
        """True si la página se leyó con normalidad (HTTP 200 sin reto)."""
        return self.outcome == STATUS_OK and self.code == 200


class HttpClient:
    """Cliente con robots.txt, pausa mínima por sitio, presupuesto de tiempo, circuito y registro."""

    def __init__(self, fetcher: Fetcher = curl_fetch, delay_s: float = DEFAULT_DELAY_S,
                 budget_s: float = DEFAULT_BUDGET_S, clock: Callable[[], float] = time.time,
                 sleeper: Callable[[float], None] = time.sleep) -> None:
        self.fetcher, self.base_delay, self.budget_s = fetcher, delay_s, budget_s
        self.clock, self.sleeper = clock, sleeper
        self.started = clock()
        self.log: list[RequestRecord] = []
        self._last_request: dict[str, float] = {}
        self._robots: dict[str, Optional[list[RobotsGroup]]] = {}
        self._delay: dict[str, float] = {}
        self._dead: dict[str, tuple[str, str]] = {}
        self._cache: dict[str, Response] = {}

    # ------------------------------------------------------------------ utilidades internas
    def _record(self, store: str, url: str, code: int, outcome: str, reason: str, ms: int) -> None:
        """Añade una línea al registro de peticiones."""
        self.log.append(RequestRecord(format_utc(utc_now()), store, url, code, outcome, reason, ms))

    def _pause(self, host: str) -> None:
        """Espera hasta cumplir la pausa mínima entre peticiones al mismo sitio."""
        gap = self._delay.get(host, self.base_delay) - (self.clock() - self._last_request.get(host, 0.0))
        if gap > 0:
            self.sleeper(gap)
        self._last_request[host] = self.clock()

    def _skip(self, store: str, url: str, outcome: str, reason: str, status: str = STATUS_PENDING) -> Response:
        """Registra una petición NO realizada (robots, circuito, presupuesto) y devuelve un Response sin cuerpo."""
        self._record(store, url, 0, outcome, reason, 0)
        return Response(0, "", reason, status)

    def _timed_fetch(self, url: str, timeout_s: int) -> tuple[RawFetch, int]:
        """Hace la petición y devuelve (resultado, milisegundos)."""
        started = self.clock()
        raw = self.fetcher(url, timeout_s)
        return raw, int((self.clock() - started) * 1000)

    # ------------------------------------------------------------------ robots.txt
    def _load_robots(self, store: str, host: str) -> None:
        """Descarga y analiza robots.txt de un sitio (una vez por ejecución)."""
        url = "https://%s/robots.txt" % host
        self._pause(host)
        (code, body, error), ms = self._timed_fetch(url, 20)
        readable = code == 200 and re.search(r"(?im)^\s*user-agent\s*:", body)
        if readable:
            self._robots[host] = parse_robots(body)
            self._record(store, url, code, STATUS_OK, "", ms)
        elif code in (404, 410):
            self._robots[host] = []
            self._record(store, url, code, STATUS_OK, "sin robots.txt: sin reglas publicadas", ms)
        else:
            self._robots[host] = None
            outcome, reason = classify_response(code, body, error) or (STATUS_ERROR, "HTTP %s" % code)
            self._record(store, url, code, outcome, reason, ms)

    def robots_allows(self, store: str, host: str, path: str) -> tuple[bool, str]:
        """(permitido, motivo). Si robots.txt no se puede leer NO se pide nada hasta poder comprobarlo."""
        if host not in self._robots:
            self._load_robots(store, host)
        groups = self._robots[host]
        if groups is None:
            return False, "robots.txt no legible: no se pide hasta poder comprobar las normas del sitio"
        decision = decide(groups, path)
        if decision.crawl_delay:
            self._delay[host] = max(self.base_delay, decision.crawl_delay)
        if decision.allowed:
            return True, ""
        return False, "robots.txt prohíbe esta ruta (regla %s)" % decision.rule

    # ------------------------------------------------------------------ petición pública
    def over_budget(self) -> bool:
        """True si se agotó el presupuesto total de tiempo de la ejecución."""
        return self.clock() - self.started > self.budget_s

    def get(self, store: str, url: str, timeout_s: int = 30) -> Response:
        """Pide una URL respetando circuito, presupuesto, robots.txt y pausa. Las lecturas repetidas usan caché."""
        if url in self._cache:
            return self._cache[url]
        response = self._get_uncached(store, url, timeout_s)
        if response.outcome in (STATUS_OK, STATUS_ERROR, STATUS_BLOCKED, STATUS_MAINTENANCE):
            self._cache[url] = response
        return response

    def _get_uncached(self, store: str, url: str, timeout_s: int) -> Response:
        """Una petición real (si las reglas lo permiten)."""
        parts = urlparse(url)
        host = parts.hostname or ""
        path = parts.path + ("?" + parts.query if parts.query else "")
        if host in self._dead:
            cause, reason = self._dead[host]
            return self._skip(store, url, "circuit_open", "sitio cortado en esta ejecución: " + reason, cause)
        if self.over_budget():
            return self._skip(store, url, "skipped_budget", "presupuesto de tiempo agotado")
        allowed, why = self.robots_allows(store, host, path)
        if not allowed:
            return self._skip(store, url, "robots", why)
        self._pause(host)
        (code, body, error), ms = self._timed_fetch(url, timeout_s)
        verdict = classify_response(code, body, error)
        if verdict is None:
            self._record(store, url, code, STATUS_OK, "", ms)
            return Response(code, body, "", STATUS_OK)
        outcome, reason = verdict
        if outcome in (STATUS_BLOCKED, STATUS_MAINTENANCE) or (outcome == STATUS_ERROR and code == 0):
            self._dead[host] = (outcome, reason)
            LOG_tracker_net_http.warning("sitio cortado (%s) %s: %s", outcome, host, reason)
        self._record(store, url, code, outcome, reason, ms)
        return Response(code, body, reason, outcome)

    def request_count(self) -> int:
        """Número de líneas del registro (peticiones reales y omitidas)."""
        return len(self.log)

# ====================================================================== tracker.net.offline
"""Fetcher sin red para pruebas y demostraciones: sirve HTML guardado según un manifiesto JSON.

Manifiesto: {"https://sitio/ruta": {"file": "ruta/relativa.html[.gz]", "code": 200}, ...}.
Una URL que no figura en el manifiesto responde HTTP 404 (nunca sale a internet).
"""

import gzip
import json
from pathlib import Path
from typing import Union


def read_text_file(path: Path) -> str:
    """Lee un archivo de texto, descomprimiendo .gz de forma transparente."""
    if path.suffix == ".gz":
        return gzip.decompress(path.read_bytes()).decode("utf-8", "replace")
    return path.read_text(encoding="utf-8", errors="replace")


class ManifestFetcher:
    """Fetcher compatible con HttpClient que lee las respuestas de disco."""

    def __init__(self, manifest: Union[str, Path, dict], base_dir: Union[str, Path, None] = None) -> None:
        if isinstance(manifest, dict):
            self.entries, self.base = manifest, Path(base_dir or ".")
        else:
            path = Path(manifest)
            self.entries = json.loads(path.read_text(encoding="utf-8"))
            self.base = Path(base_dir) if base_dir else path.parent
        self.requested: list[str] = []

    def __call__(self, url: str, timeout_s: int = 30) -> RawFetch:
        """Devuelve (código, cuerpo, error) para la URL; 404 si no está en el manifiesto."""
        self.requested.append(url)
        entry = self.entries.get(url)
        if entry is None:
            return 404, "", ""
        if entry.get("error"):
            return 0, "", str(entry["error"])
        body = read_text_file(self.base / entry["file"]) if entry.get("file") else entry.get("body", "")
        return int(entry.get("code", 200)), body, ""

# ====================================================================== tracker.parsing
"""Utilidades de lectura compartidas por todos los scrapers: JSON-LD, números, disponibilidad, variantes.

Una sola copia de cada función (antes estaban duplicadas en 3-5 scripts).
"""

import json
import re
from dataclasses import dataclass
from typing import Any, Optional
from urllib.parse import urljoin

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

# ====================================================================== tracker.processing
"""Limpieza, normalización y validación de observaciones antes de guardarlas.

Garantías: ningún precio llega a la base como «verificado» si es un rango, 0, otra moneda, está fuera de un
rango plausible, contradice la configuración buscada o se desvía de forma anómala del histórico.
"""

import logging
import math
import statistics
from dataclasses import dataclass, field
from typing import Callable, Iterable, Mapping, Optional

LOG_tracker_processing = logging.getLogger("tracker.processing")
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
        LOG_tracker_processing.warning("observación descartada: %s", item.reason)
    return result

# ====================================================================== tracker.scrapers.base
"""Clase base de los scrapers: interfaz común (name, mode, run) y ayudas para construir observaciones.

Cada tienda es un módulo independiente. El pipeline aísla las excepciones por tienda; aquí se aíslan
además por configuración, de modo que un fallo con un producto no impide leer los demás.
"""

import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Mapping, Optional

LOG_tracker_scrapers_base = logging.getLogger("tracker.scrapers")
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
                LOG_tracker_scrapers_base.exception("%s: fallo con %s", self.name, spec.config_id)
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

# ====================================================================== tracker.scrapers.apple
"""Apple Store BE: lista de configuraciones comprables (<noscript>) + precios de PRODUCT_SELECTION_BOOTSTRAP + ficha."""

import json
import re
from typing import Optional
from urllib.parse import quote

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

# ====================================================================== tracker.scrapers.cashconverters
"""Cash Converters BE (SEGUNDA MANO): categoría de portátiles + fichas. Su buscador interno está PROHIBIDO por robots.txt.

La lista incluye artículos agotados: el stock real se lee en la ficha (JSON-LD offers.availability).
"""

import html
import re
from dataclasses import dataclass
from typing import Optional

_CARD_RE = re.compile(r'<article class="product-miniature.*?</article>', re.S)
_LINK_RE = re.compile(r'href="([^"]+/(\d+)-([^"]+)\.html)"')
_PRICE_RE = re.compile(r'class="price"[^>]*>\s*([\d\s.,\xa0]+)\s*€')
_CITY_RE = re.compile(r"storefront</i>\s*([^<]+)<")
_CYCLES_RE = re.compile(r"(\d+) ?cycles?")


@dataclass
class Card:
    """Tarjeta de la lista de categoría."""

    item_id: str
    url: str
    slug: str
    price: Optional[float]
    city: str


def parse_cards(body: str) -> list[Card]:
    """Tarjetas <article class="product-miniature"> de una página de categoría."""
    cards = []
    for article in _CARD_RE.findall(body):
        link = _LINK_RE.search(article)
        if not link:
            continue
        price, city = _PRICE_RE.search(article), _CITY_RE.search(article)
        cards.append(Card(link.group(2), link.group(1), link.group(3), parse_number(price.group(1).replace("\xa0", "").replace(" ", "")) if price else None,
                          html.unescape(city.group(1)).strip().title() if city else ""))
    return cards


class CashConvertersScraper(Scraper):
    """Segunda mano: sus precios llevan condition='segunda_mano' y nunca se mezclan con los nuevos."""

    condition = CONDITION_USED
    seed_kinds = ("listings",)

    def target_specs(self, ctx: ScrapeContext) -> list[ProductSpec]:
        """Todas las configuraciones consultadas: la categoría es común a todas."""
        return list(ctx.specs) if self.config.options.get("category_url") else []

    def crawl_category(self, ctx: ScrapeContext) -> tuple[dict[str, Card], Optional[Response], int]:
        """Recorre las páginas de la categoría hasta que no aparezcan tarjetas nuevas."""
        base = str(self.config.options["category_url"])
        cards: dict[str, Card] = {}
        last: Optional[Response] = None
        pages = 0
        for page in range(1, int(self.config.options.get("max_pages", 90)) + 1):
            last = self.get(ctx, base if page == 1 else "%s?page=%d" % (base, page))
            pages = page
            if not last.ok:
                break
            fresh = [c for c in parse_cards(last.body) if c.item_id not in cards]
            cards.update({c.item_id: c for c in fresh})
            if not fresh:
                break
        return cards, last, pages

    def run(self, ctx: ScrapeContext) -> list[Observation]:
        """Rastrea la categoría una vez y busca candidatas para cada configuración."""
        specs = self.target_specs(ctx)
        if not specs:
            return []
        cards, last, pages = self.crawl_category(ctx)
        base = str(self.config.options["category_url"])
        if not cards:
            response = last or Response(0, "", "sin lectura", STATUS_NOT_FOUND)
            return [self.failure(s, base, response) for s in specs]
        rows: list[Observation] = []
        for spec in specs:
            try:
                rows.extend(self.rows_for_spec(ctx, spec, list(cards.values()), pages))
            except Exception as exc:
                rows.append(self.observation(spec, url=base, query_status="error", note="excepción: %r" % exc))
        return rows

    def scrape_spec(self, ctx: ScrapeContext, spec: ProductSpec) -> list[Observation]:  # pragma: no cover - run() lo cubre
        """No se usa: la categoría se rastrea una sola vez en run()."""
        return self.run(ScrapeContext(ctx.http, [spec], ctx.env))

    def candidate_cards(self, cards: list[Card], spec: ProductSpec) -> list[Card]:
        """Tarjetas cuyo texto de URL no contradice la configuración (chip exacto, sin Intel/accesorios)."""
        found = [c for c in cards if matches_spec(c.slug, spec, self.condition, (), allow_partial=True)]
        return sorted(found, key=lambda c: c.price or 9e9)

    def rows_for_spec(self, ctx: ScrapeContext, spec: ProductSpec, cards: list[Card], pages: int) -> list[Observation]:
        """Fichas de las candidatas más baratas; solo las EN STOCK y con configuración confirmada."""
        base = str(self.config.options["category_url"])
        keep, max_sheets = int(self.config.options.get("keep", 5)), int(self.config.options.get("max_sheets", 25))
        candidates = self.candidate_cards(cards, spec)
        rows: list[Observation] = []
        for card in candidates[:max_sheets]:
            row = self.read_sheet(ctx, spec, card)
            if row is not None:
                rows.append(row)
            if len([r for r in rows if r.verified]) >= keep:
                break
        rows.sort(key=lambda r: r.price_eur or 9e9)
        return rows[:keep] or [self.observation(
            spec, url=base, note="0 artículos InStock de esta config (candidatas por nombre: %d; páginas leídas de la categoría: %d)" % (len(candidates), pages))]

    def read_sheet(self, ctx: ScrapeContext, spec: ProductSpec, card: Card) -> Optional[Observation]:
        """Ficha de un artículo: None si no se lee, está agotado o contradice la configuración."""
        response = self.get(ctx, card.url)
        if not response.ok:
            return None
        product = find_json_ld_product(json_ld_objects(response.body), with_offers=False)
        offer = first_offer(product.get("offers")) if product else {}
        availability = availability_code(offer.get("availability")) if offer else ("OutOfStock" if "rupture de stock" in response.body.lower() else "unknown")
        if availability != AVAIL_IN_STOCK or not product:
            return None
        text = html.unescape("%s %s" % (product.get("name", ""), product.get("description", "")))
        level = match_level(parse_title(text), spec)
        if level == MATCH_NONE or parse_title(text).excluded:
            return None  # la ficha contradice la configuración buscada: se descarta
        parsed = parse_title(text)
        confirmed = parsed.ram_gb == spec.ram_gb and parsed.storage_gb == spec.storage_gb  # como v2: RAM y disco deben constar
        layout = "QWERTY" if "qwerty" in normalize_text(text + card.url) else ""
        cycles = _CYCLES_RE.search(normalize_text(text + " " + card.url))
        note = "tienda %s; %s; %sgarantía 1 año; reserva 24 h; pago Cash/Bancontact/Eco-cheques%s" % (
            card.city, ("%s ciclos de batería" % cycles.group(1)) if cycles else "ciclos de batería no constan",
            "teclado QWERTY; " if layout else "", "" if confirmed else " | config sin confirmar en la ficha (RAM/disco no constan)")
        if confirmed and parsed.screen_in is None:
            note += "; tamaño de pantalla no consta en la ficha"
        return self.observation(
            spec, url=card.url, variant="%s #%s" % (card.city, card.item_id), title=clean_spaces(str(product.get("name", ""))),
            price_eur=parse_number(offer.get("price")), currency=str(offer.get("priceCurrency") or "EUR"), availability=availability,
            query_status="ok" if confirmed else STATUS_NOT_FOUND, verified=confirmed,
            evidence="ficha ld+json Product.offers.price + offers.availability=InStock", note=note)

# ====================================================================== tracker.scrapers.jsonld_product
"""Lector genérico de fichas con JSON-LD Product y scraper base «semillas + listado» (Coolblue, Vanden Borre).

Cada tienda solo aporta: la expresión de enlaces de producto, un filtro de URL y, si quiere, un autochequeo.
"""

import re
from dataclasses import dataclass
from typing import Callable, Optional
from urllib.parse import urljoin


@dataclass
class ProductPage:
    """Ficha de producto leída de JSON-LD."""

    name: str
    price: Optional[float]
    currency: str
    availability: str
    old_price: Optional[float]


def read_product_page(body: str, accept_name: Optional[Callable[[str], bool]] = None) -> Optional[ProductPage]:
    """Primer Product con oferta (y nombre aceptado) del JSON-LD de la página."""
    for obj in json_ld_objects(body):
        offer = first_offer(obj.get("offers"))
        if obj.get("@type") != "Product" or not offer:
            continue
        name = str(obj.get("name", ""))
        if accept_name and not accept_name(name):
            continue
        old = [parse_number(s.get("price")) for s in offer.get("priceSpecification", [])
               if isinstance(s, dict) and "Strikethrough" in str(s.get("priceType"))]
        return ProductPage(name, parse_number(offer.get("price")), str(offer.get("priceCurrency") or "EUR"),
                           availability_code(offer.get("availability")), old[0] if old else None)
    return None


class ListingProductScraper(Scraper):
    """Fichas semilla + enlaces descubiertos en listados, con autochequeo opcional por tienda."""

    link_pattern: "re.Pattern[str]" = re.compile(r"$^")
    max_rows = 5
    stop_at_first = False
    evidence = "ld+json Product.offers.price"

    def accept_link(self, url: str, spec: ProductSpec) -> bool:
        """¿El enlace descubierto parece de esta configuración? (por el texto de la URL)"""
        slug = url.rsplit("/", 1)[-1].rsplit(".", 1)[0]
        return matches_spec(slug, spec, self.condition)

    def normalize_link(self, link: str, base: str) -> str:
        """URL absoluta de un enlace encontrado en el HTML."""
        return urljoin(base, link)

    def verify(self, page: ProductPage, body: str, spec: ProductSpec) -> tuple[bool, str]:
        """Autochequeo extra (precio visible, etc.). Por defecto solo exige que el nombre coincida con la configuración."""
        return matches_spec(page.name, spec, self.condition), ""

    def discover(self, ctx: ScrapeContext, spec: ProductSpec) -> tuple[list[str], Optional[Observation]]:
        """URLs de fichas (semillas + enlaces filtrados de los listados) y, si un listado falló, su observación de fallo."""
        urls = self.config.seed_urls(spec.config_id, "products")
        known = {u.rsplit("/", 1)[-1] for u in urls}
        failed: Optional[Observation] = None
        for listing in self.config.seed_urls(spec.config_id, "listings"):
            response = self.get(ctx, listing)
            if not response.ok:
                failed = self.failure(spec, listing, response)
                continue
            for link in dict.fromkeys(self.link_pattern.findall(response.body)):
                absolute = self.normalize_link(link, listing)
                if self.accept_link(absolute, spec) and absolute.rsplit("/", 1)[-1] not in known:
                    urls.append(absolute)
                    known.add(absolute.rsplit("/", 1)[-1])
        return urls[: max(self.max_rows, len(self.config.seed_urls(spec.config_id, "products")))], failed

    def read_row(self, ctx: ScrapeContext, spec: ProductSpec, url: str) -> Observation:
        """Lee una ficha y construye su observación (verificada solo si pasa el autochequeo)."""
        response = self.get(ctx, url)
        if not response.ok:
            return self.failure(spec, url, response)
        page = read_product_page(response.body)
        if page is None:
            return self.observation(spec, url=url, note="sin JSON-LD Product")
        verified, problem = self.verify(page, response.body, spec)
        verified = bool(verified and page.price is not None)
        old = "precio anterior tachado %s EUR; " % page.old_price if page.old_price else ""
        return self.observation(
            spec, url=url, title=page.name, price_eur=page.price, currency=page.currency, availability=page.availability,
            query_status=ok_status(verified), verified=verified, variant=keyboard_layout(page.name),
            evidence=self.evidence, note=old + ("" if verified else "AUTOCHEQUEO FALLA: %s" % (problem or "config o precio no coinciden")))

    def scrape_spec(self, ctx: ScrapeContext, spec: ProductSpec) -> list[Observation]:
        """La mejor observación (la verificada más barata) entre las fichas revisadas."""
        urls, failed = self.discover(ctx, spec)
        rows: list[Observation] = []
        for url in urls:
            rows.append(self.read_row(ctx, spec, url))
            if self.stop_at_first and rows[-1].verified:
                break
        if not rows:
            return [failed or self.observation(spec, query_status=STATUS_NOT_FOUND, note="sin fichas candidatas")]
        best = self.best_verified(rows)
        if best is None:
            best = failed if failed and all(r.query_status != "ok" for r in rows) and all(r.price_eur is None for r in rows) else rows[0]
        if best.price_eur is not None:
            best.note += " | variantes revisadas: " + "; ".join("%s=%s" % (r.title[-30:], r.price_eur) for r in rows)
        return [best]

# ====================================================================== tracker.scrapers.coolblue
"""Coolblue.be: ficha JSON-LD (precio actual) contrastada con el importe visible en el HTML."""

import re

_VISIBLE_PRICE_RE = re.compile(r"(\d{1,3}(?:\.\d{3})*)(?:<!-- -->)?,-")


def visible_prices(body: str) -> set[int]:
    """Importes enteros mostrados en el HTML («1.339,-»)."""
    return {int(m.replace(".", "")) for m in _VISIBLE_PRICE_RE.findall(body)}


class CoolblueScraper(ListingProductScraper):
    """Conector de Coolblue: solo variantes AZERTY; el precio JSON-LD debe verse también en el HTML."""

    link_pattern = re.compile(r'href="(https://www\.coolblue\.be/(?:fr|en|nl)/(?:produit|product)/\d+/[^"]+)"')
    evidence = "ld+json Product.offers.price (precio actual); igual al importe visible en el HTML"

    def accept_link(self, url: str, spec: ProductSpec) -> bool:
        """Solo enlaces AZERTY cuyo texto describe exactamente la configuración."""
        slug = url.rsplit("/", 1)[-1][:-5]
        return "azerty" in url and matches_spec(slug, spec, self.condition)

    def verify(self, page: ProductPage, body: str, spec: ProductSpec) -> tuple[bool, str]:
        """Configuración del nombre exacta y precio JSON-LD presente en el HTML visible."""
        if not matches_spec(page.name, spec, self.condition):
            return False, "el nombre de la ficha no coincide con la configuración"
        if page.price is None or page.price not in visible_prices(body):
            return False, "el precio JSON-LD no coincide con el importe visible"
        return True, ""

# ====================================================================== tracker.scrapers.offer_list
"""Scraper base para páginas con listas de ofertas en JSON-LD (variantes, ItemList): MediaMarkt, Krefel."""

from typing import Optional


class OfferListScraper(Scraper):
    """Lee ofertas de las páginas semilla, elige la AZERTY más barata de la configuración y la contrasta."""

    site_root = ""
    evidence = "ld+json de la página (variante más barata AZERTY)"
    accepted_layouts = ("qwerty",)  # teclados rechazados
    require_azerty = True

    def candidates(self, records: list[OfferRecord], spec: ProductSpec) -> list[OfferRecord]:
        """Ofertas con precio, URL y configuración exacta; solo AZERTY."""
        return [r for r in records if r.price and r.url and (not self.require_azerty or "azerty" in r.name.lower())
                and matches_spec(r.name, spec, self.condition, self.accepted_layouts)]

    def cross_check(self, ctx: ScrapeContext, spec: ProductSpec, record: OfferRecord) -> tuple[bool, str, str]:
        """(verificado, disponibilidad, evidencia). Por defecto no hay contraste adicional."""
        return True, record.availability, self.evidence

    def row_for(self, ctx: ScrapeContext, spec: ProductSpec, page_url: str, options: list[OfferRecord]) -> Observation:
        """Observación de la oferta más barata, con las demás variantes en la nota."""
        best = min(options, key=lambda r: r.price or 0)
        verified, availability, evidence = self.cross_check(ctx, spec, best)
        others = "; ".join("%s=%s" % (" / ".join(r.name.split(" - ")[-2:]), r.price) for r in options if r.price != best.price)[:300]
        return self.observation(
            spec, url=best.url, title=best.name, price_eur=best.price, availability=availability if verified else "unknown",
            query_status=ok_status(verified), verified=verified, variant=keyboard_layout(best.name), evidence=evidence,
            note=("otras variantes AZERTY: " + others if others else "") + ("" if verified else " | AUTOCHEQUEO FALLA"))

    def scrape_spec(self, ctx: ScrapeContext, spec: ProductSpec) -> list[Observation]:
        """Recorre las semillas hasta encontrar ofertas de la configuración."""
        last: Optional[Observation] = None
        urls = self.config.seed_urls(spec.config_id, "products") + self.config.seed_urls(spec.config_id, "listings")
        for url in urls:
            response = self.get(ctx, url)
            if not response.ok:
                last = self.failure(spec, url, response)
                continue
            options = self.candidates(offer_records(json_ld_objects(response.body), self.site_root), spec)
            if options:
                return [self.row_for(ctx, spec, url, options)]
            last = self.observation(spec, url=url, query_status=STATUS_NOT_FOUND, note="sin variante AZERTY de esta configuración en la página")
        return [last] if last else [self.observation(spec, note="sin URL semilla")]

# ====================================================================== tracker.scrapers.krefel
"""Krefel: conector LISTO pero PENDIENTE (CDN en HTTP 500 y robots.txt ilegible desde este entorno: no se pide nada).

Cuando haya HTML real validado se afinarán los selectores; hoy solo lee JSON-LD schema.org (ItemList/Product).
"""


class KrefelScraper(OfferListScraper):
    """Lista de búsqueda de krefel.be leída por JSON-LD, sin suponer otra estructura."""

    site_root = "https://www.krefel.be"
    require_azerty = False
    evidence = "ld+json ItemList de la página de búsqueda"

# ====================================================================== tracker.scrapers.link_only
"""Solo enlaces (Amazon.fr, Bol.com): CERO peticiones. Decisión del usuario; ver NOTAS_CONDICIONES.md."""

import re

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

# ====================================================================== tracker.scrapers.mediamarkt
"""MediaMarkt.be: JSON-LD hasVariant/ItemList; la variante más barata se contrasta con su propia ficha."""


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

# ====================================================================== tracker.scrapers.official_feed
"""Fuente OFICIAL/autorizada (Fnac, Kieskeurig): feed CSV de afiliados o API. Sin acceso: solo enlace, sin peticiones."""

import csv
import datetime as dt
import io
import os
from typing import Optional

NAME_COLUMNS = ("product_name", "name", "title", "nom")
PRICE_COLUMNS = ("search_price", "price", "prix")
LINK_COLUMNS = ("merchant_deep_link", "aw_deep_link", "url", "link")
STOCK_COLUMNS = ("in_stock", "availability", "stock")
IN_STOCK_WORDS = ("1", "true", "yes", "oui", "in stock", "en stock")


def pick(row: dict, columns: tuple[str, ...]) -> str:
    """Primer valor no vacío entre varias posibles columnas."""
    return next((row[c] for c in columns if c in row and row[c]), "")


def read_feed(path: str) -> list[dict]:
    """Lee un CSV/TSV de feed (detecta el separador)."""
    with open(path, encoding="utf-8-sig", newline="") as handle:
        text = handle.read()
    dialect = csv.Sniffer().sniff(text[:4000], delimiters=",;\t|")
    return list(csv.DictReader(io.StringIO(text), dialect=dialect))


class OfficialFeedScraper(Scraper):
    """Lee el feed indicado por la variable de entorno de la tienda; sin feed, devuelve «solo enlace/pendiente»."""

    mode = MODE_OFFICIAL
    seed_kinds = ("links",)

    def target_specs(self, ctx: ScrapeContext) -> list[ProductSpec]:
        """Todas las configuraciones: un feed cubre el catálogo completo."""
        return list(ctx.specs)

    def link_for(self, spec: ProductSpec) -> str:
        """Enlace a la tienda para esta configuración (semilla propia o enlace general)."""
        own = self.config.seed_urls(spec.config_id, "links")
        return own[0] if own else str(self.config.options.get("link", ""))

    def scrape_spec(self, ctx: ScrapeContext, spec: ProductSpec) -> list[Observation]:
        """Lee el feed si está disponible; si no, deja la tienda pendiente de fuente oficial."""
        env_name = str(self.config.options.get("env", ""))
        path = ctx.env.get(env_name, "")
        if not (path and os.path.exists(path)):
            return [self.observation(spec, url=self.link_for(spec), query_status=STATUS_PENDING_OFFICIAL,
                                     note="Conector preparado; falta acceso oficial/autorizado (feed de afiliados o API). Variable %s sin definir" % env_name)]
        return [self.row_from_feed(spec, read_feed(path), path)]

    def row_from_feed(self, spec: ProductSpec, rows: list[dict], path: str) -> Observation:
        """La fila de feed más barata que coincide EXACTAMENTE con la configuración."""
        options = [(parse_number(pick(r, PRICE_COLUMNS)), r) for r in rows
                   if matches_spec(pick(r, NAME_COLUMNS), spec, self.condition) and parse_number(pick(r, PRICE_COLUMNS))]
        if not options:
            return self.observation(spec, url=self.link_for(spec), query_status=STATUS_NOT_FOUND, note="feed oficial leído sin esta configuración")
        price, row = min(options, key=lambda o: o[0])  # type: ignore[arg-type,return-value]
        in_stock = pick(row, STOCK_COLUMNS).lower() in IN_STOCK_WORDS
        modified = dt.datetime.fromtimestamp(os.path.getmtime(path), dt.timezone.utc).strftime("%Y-%m-%d")
        return self.observation(
            spec, url=pick(row, LINK_COLUMNS) or self.link_for(spec), title=pick(row, NAME_COLUMNS), price_eur=price,
            availability="InStock" if in_stock else "unknown", query_status=STATUS_OK, verified=True,
            evidence="feed oficial %s (modificado %s)" % (os.path.basename(path), modified))

# ====================================================================== tracker.scrapers.vandenborre
"""Vanden Borre: conector LISTO pero PENDIENTE (robots.txt no legible desde el entorno actual: no se pide nada)."""

import re


class VandenBorreScraper(ListingProductScraper):
    """Fichas JSON-LD de vandenborre.be; se detiene en la primera ficha verificada."""

    link_pattern = re.compile(r'href="((?:https://www\.vandenborre\.be)?/apple-macbook/[a-z0-9-]+)"')
    stop_at_first = True
    evidence = "ld+json Product.offers.price (Product cuyo name coincide con la config)"

# ====================================================================== tracker.scrapers.registry
"""Registro de scrapers: de la clave `implementation` de stores.toml a la clase."""

from typing import Iterable, Optional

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

# ====================================================================== tracker.storage
"""Almacenamiento histórico en SQLite (base de datos PRINCIPAL; un archivo .db persistente).

La tabla `observations` es inmutable: disparadores impiden UPDATE y DELETE. Import/export CSV y copias
`backup` son solo respaldo y migración, no parte del flujo diario.
"""

import csv
import logging
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Optional

LOG_tracker_storage = logging.getLogger("tracker.storage")

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY, started_at TEXT NOT NULL, finished_at TEXT, trigger_kind TEXT NOT NULL DEFAULT 'manual',
    status TEXT NOT NULL DEFAULT 'running', note TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS products (
    config_id TEXT PRIMARY KEY, family TEXT NOT NULL, screen_in INTEGER NOT NULL, chip TEXT NOT NULL, ram_gb INTEGER NOT NULL,
    storage_gb INTEGER NOT NULL, generation INTEGER NOT NULL, label TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'verified');
CREATE TABLE IF NOT EXISTS stores (
    store_id TEXT PRIMARY KEY, name TEXT NOT NULL, mode TEXT NOT NULL DEFAULT 'scraper', status_note TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS observations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL REFERENCES runs(run_id),
    observed_at TEXT NOT NULL, observed_local TEXT NOT NULL,
    store_id TEXT NOT NULL, config_id TEXT NOT NULL,
    condition TEXT NOT NULL CHECK (condition IN ('nuevo','segunda_mano')),
    variant TEXT NOT NULL DEFAULT '',
    price_eur REAL, previous_price_eur REAL,
    availability TEXT NOT NULL DEFAULT 'unknown', url TEXT NOT NULL DEFAULT '',
    query_status TEXT NOT NULL CHECK (query_status IN
        ('ok','blocked','maintenance','error','pending','link_only','pending_official_source','not_found')),
    verified INTEGER NOT NULL DEFAULT 0 CHECK (verified IN (0,1)),
    suspicious INTEGER NOT NULL DEFAULT 0 CHECK (suspicious IN (0,1)),
    currency TEXT NOT NULL DEFAULT 'EUR', title TEXT NOT NULL DEFAULT '', evidence TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    UNIQUE (run_id, store_id, config_id, condition, variant));
CREATE TABLE IF NOT EXISTS request_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL, ts TEXT NOT NULL, store_id TEXT NOT NULL,
    url TEXT NOT NULL, http INTEGER NOT NULL, outcome TEXT NOT NULL, reason TEXT NOT NULL DEFAULT '', ms INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS idx_obs_series ON observations (store_id, config_id, condition, variant, observed_at);
CREATE INDEX IF NOT EXISTS idx_obs_run ON observations (run_id);
CREATE INDEX IF NOT EXISTS idx_obs_config ON observations (config_id, condition, observed_at);
CREATE INDEX IF NOT EXISTS idx_reqlog_run ON request_log (run_id);
CREATE TRIGGER IF NOT EXISTS observations_no_update BEFORE UPDATE ON observations
BEGIN SELECT RAISE(ABORT, 'observations es inmutable: UPDATE no permitido'); END;
CREATE TRIGGER IF NOT EXISTS observations_no_delete BEFORE DELETE ON observations
BEGIN SELECT RAISE(ABORT, 'observations es inmutable: DELETE no permitido'); END;
"""

CSV_COLUMNS = ["run_id", "observed_at", "observed_local", "store", "config_id", "condition", "variant", "price_eur",
               "previous_price_eur", "availability", "url", "query_status", "verified", "suspicious", "currency",
               "title", "evidence", "note"]
LEGACY_COLUMNS = ["fecha", "producto", "tienda", "estado", "precio", "pago_3_veces", "verificado"]
_LEGACY_CITY_RE = re.compile(r"^(.*?)\s*\((.*)\)\s*$")
YES_WORDS = ("sí", "si", "yes", "true", "1")
# Los scrapers antiguos solo leían variantes AZERTY y no guardaban la variante: al migrar se les asigna para que la serie de hoy
# (variante «AZERTY») continúe la histórica y no salga como «nueva oferta».
LEGACY_DEFAULT_VARIANT = {"coolblue": "AZERTY", "mediamarkt": "AZERTY", "vanden-borre": "AZERTY", "krefel": "AZERTY"}


def slugify(name: str) -> str:
    """Identificador de tienda: minúsculas y guiones («Cash Converters» -> cash-converters)."""
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


@dataclass
class ImportReport:
    """Resumen de una importación (CSV o migración)."""

    inserted: int = 0
    skipped_duplicates: int = 0
    unpriced: int = 0
    unknown: int = 0


def _number_or_none(value: object) -> Optional[float]:
    """Celda CSV a número (vacío -> None)."""
    return None if value in (None, "") else float(str(value))


@dataclass
class DbCheck:
    """Resultado de comprobar un archivo .db antes de fiarse de él (recuperación desde Drive, copias)."""

    ok: bool = False
    rows: int = 0
    runs: int = 0
    last_observed_at: str = ""
    error: str = ""


def inspect_db(path: str) -> DbCheck:
    """Comprueba que `path` es una base SQLite íntegra con el esquema del seguimiento. Nunca lanza: devuelve el motivo."""
    if not Path(path).is_file() or Path(path).stat().st_size == 0:
        return DbCheck(error="el archivo no existe o está vacío")
    try:
        conn = sqlite3.connect("file:%s?mode=ro" % path, uri=True)
        try:
            verdict = conn.execute("PRAGMA integrity_check").fetchone()[0]
            if verdict != "ok":
                return DbCheck(error="integrity_check: %s" % verdict)
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if not {"observations", "runs", "stores", "products"} <= tables:
                return DbCheck(error="faltan tablas del esquema (hay: %s)" % ", ".join(sorted(tables)))
            rows, last = conn.execute("SELECT COUNT(*), COALESCE(MAX(observed_at), '') FROM observations").fetchone()
            return DbCheck(True, rows, conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0], last)
        finally:
            conn.close()
    except sqlite3.Error as exc:
        return DbCheck(error="%s: %s" % (type(exc).__name__, exc))


GENERATION_RE = re.compile(r"^prices-(\d{8}T\d{6}Z)-n(\d{6,})\.db$")


def generation_name(rows: int, stamp: str) -> str:
    """Nombre de una copia de la base en Drive: prices-<UTC>-n<filas>.db (p. ej. prices-20261231T070746Z-n000036.db)."""
    return "prices-%s-n%06d.db" % (stamp, rows)


def generation_order(titles: list[str]) -> list[str]:
    """Títulos de copias ordenados de MÁS a MENOS preferible para restaurar: más filas (más completa) y, a igualdad, la más reciente.
    Se ignoran los que no siguen el patrón (otros archivos de la carpeta)."""
    parsed = [(int(m.group(2)), m.group(1), t) for t in titles for m in [GENERATION_RE.match(t.strip())] if m]
    return [t for _, _, t in sorted(parsed, reverse=True)]


class Storage:
    """Acceso a la base de datos SQLite del histórico."""

    def __init__(self, path: str = "data/prices.db") -> None:
        self.path = path
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(path)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)

    def close(self) -> None:
        """Cierra la conexión."""
        self.conn.close()

    # ------------------------------------------------------------------ catálogos y ejecuciones
    def upsert_products(self, catalog: Catalog) -> None:
        """Registra/actualiza las configuraciones del catálogo (tabla products)."""
        for spec in catalog:
            self.conn.execute(
                "INSERT INTO products (config_id, family, screen_in, chip, ram_gb, storage_gb, generation, label, status) "
                "VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(config_id) DO UPDATE SET label=excluded.label, status=excluded.status",
                (spec.config_id, spec.family, spec.screen_in, spec.chip, spec.ram_gb, spec.storage_gb, spec.generation,
                 spec.display_name, spec.status))
        self.conn.commit()

    def upsert_store(self, name: str, mode: str = "scraper", note: str = "") -> str:
        """Registra/actualiza una tienda y devuelve su store_id."""
        store_id = slugify(name)
        self.conn.execute(
            "INSERT INTO stores (store_id, name, mode, status_note) VALUES (?,?,?,?) "
            "ON CONFLICT(store_id) DO UPDATE SET name=excluded.name, mode=excluded.mode, status_note=excluded.status_note",
            (store_id, name, mode, note))
        self.conn.commit()
        return store_id

    def start_run(self, run_id: str, started_at: str, trigger: str = "manual") -> None:
        """Abre una ejecución."""
        self.conn.execute("INSERT OR IGNORE INTO runs (run_id, started_at, trigger_kind) VALUES (?,?,?)", (run_id, started_at, trigger))
        self.conn.commit()

    def finish_run(self, run_id: str, finished_at: str, status: str, note: str = "") -> None:
        """Cierra una ejecución (la tabla runs sí admite UPDATE; observations no)."""
        self.conn.execute("UPDATE runs SET finished_at=?, status=?, note=? WHERE run_id=?", (finished_at, status, note, run_id))
        self.conn.commit()

    def save_run(self, run_id: str, started_at: str, trigger: str, observations: Iterable[Observation],
                 requests: Iterable[RequestRecord], finished_at: str, note: str = "") -> int:
        """Guarda una ejecución COMPLETA en UNA transacción: o entran la ejecución, sus observaciones y su registro de
        peticiones, o no entra nada (un fallo a medias no deja filas parciales). Repetir con el mismo run_id no duplica."""
        rows = list(observations)
        for obs in rows:                       # las tiendas nuevas se registran antes (esa operación hace commit propio)
            if self._unknown_store(obs.store):
                self.upsert_store(obs.store)
        try:
            self.conn.execute("INSERT OR IGNORE INTO runs (run_id, started_at, trigger_kind) VALUES (?,?,?)", (run_id, started_at, trigger))
            added = self.insert_observations(run_id, rows, started_at, commit=False)
            self.conn.executemany(
                "INSERT INTO request_log (run_id, ts, store_id, url, http, outcome, reason, ms) VALUES (?,?,?,?,?,?,?,?)",
                [(run_id, r.ts, slugify(r.store), r.url, r.http, r.outcome, r.reason, r.ms) for r in requests])
            self.conn.execute("UPDATE runs SET finished_at=?, status='ok', note=? WHERE run_id=?", (finished_at, note, run_id))
            self.conn.commit()
        except Exception:
            self.conn.rollback()
            raise
        return added

    def completed_run_on(self, day: str) -> Optional[str]:
        """run_id de la ejecución completa (no migrada) cuya jornada en Bélgica es `day` (AAAA-MM-DD), o None."""
        rows = self.conn.execute(
            "SELECT run_id, started_at FROM runs WHERE status IN ('ok','imported') AND trigger_kind NOT IN ('legacy') "
            "AND run_id IN (SELECT DISTINCT run_id FROM observations) ORDER BY started_at DESC").fetchall()
        return next((r["run_id"] for r in rows if local_date(r["started_at"]) == day), None)

    def merge_db(self, path: str) -> ImportReport:
        """Incorpora las filas de OTRA base (copia anterior, otra ejecución) sin duplicar: la clave natural manda y lo existente no se toca."""
        before = self.conn.execute("SELECT COUNT(*) FROM observations").fetchone()[0]
        self.conn.commit()
        self.conn.execute("ATTACH DATABASE ? AS other", (path,))
        try:
            self.conn.execute("INSERT OR IGNORE INTO runs (run_id, started_at, finished_at, trigger_kind, status, note) "
                              "SELECT run_id, started_at, finished_at, trigger_kind, status, note FROM other.runs")
            self.conn.execute("INSERT OR IGNORE INTO stores SELECT * FROM other.stores")
            self.conn.execute("INSERT OR IGNORE INTO products SELECT * FROM other.products")
            columns = ("run_id, observed_at, observed_local, store_id, config_id, condition, variant, price_eur, previous_price_eur, "
                       "availability, url, query_status, verified, suspicious, currency, title, evidence, note")
            offered = self.conn.execute("SELECT COUNT(*) FROM other.observations").fetchone()[0]
            self.conn.execute("INSERT OR IGNORE INTO observations (%s) SELECT %s FROM other.observations ORDER BY id" % (columns, columns))
            self.conn.execute("INSERT INTO request_log (run_id, ts, store_id, url, http, outcome, reason, ms) "
                              "SELECT run_id, ts, store_id, url, http, outcome, reason, ms FROM other.request_log "
                              "WHERE run_id NOT IN (SELECT DISTINCT run_id FROM main.request_log)")
            self.conn.commit()
        except Exception:
            self.conn.rollback()
            raise
        finally:
            self.conn.execute("DETACH DATABASE other")
        after = self.conn.execute("SELECT COUNT(*) FROM observations").fetchone()[0]
        return ImportReport(inserted=after - before, skipped_duplicates=offered - (after - before))

    def run_ids(self) -> list[str]:
        """Ejecuciones con observaciones, de la más antigua a la más reciente."""
        rows = self.conn.execute("SELECT run_id FROM runs WHERE run_id IN (SELECT DISTINCT run_id FROM observations) "
                                 "ORDER BY started_at, run_id").fetchall()
        return [r["run_id"] for r in rows]

    def latest_run_id(self) -> Optional[str]:
        """La ejecución más reciente con datos (excluye migraciones antiguas solo si hay otra)."""
        ids = self.run_ids()
        return ids[-1] if ids else None

    # ------------------------------------------------------------------ escritura
    def previous_verified_price(self, key: tuple[str, str, str, str], before: str) -> Optional[float]:
        """Último precio verificado ANTERIOR (estrictamente) a `before` para la serie (tienda, config, condición, variante)."""
        store, config_id, condition, variant = key
        row = self.conn.execute(
            "SELECT price_eur FROM observations WHERE store_id=? AND config_id=? AND condition=? AND variant=? "
            "AND verified=1 AND suspicious=0 AND price_eur IS NOT NULL AND observed_at < ? ORDER BY observed_at DESC, id DESC LIMIT 1",
            (slugify(store), config_id, condition, variant, before)).fetchone()
        return row["price_eur"] if row else None

    def insert_observations(self, run_id: str, observations: Iterable[Observation], observed_at: str,
                            compute_previous: bool = True, commit: bool = True) -> int:
        """Inserta observaciones (solo INSERT). previous_price_eur se calcula al insertar. Devuelve cuántas se añadieron."""
        local = format_local(parse_utc(observed_at))
        added = 0
        for obs in observations:
            self.upsert_store(obs.store, note="") if self._unknown_store(obs.store) else None
            previous = self.previous_verified_price(obs.series_key, observed_at) if compute_previous else obs.previous_price_eur
            cursor = self.conn.execute(self._insert_sql(), self._values(obs, run_id, observed_at, local, previous))
            added += cursor.rowcount
        if commit:
            self.conn.commit()
        return added

    @staticmethod
    def _insert_sql() -> str:
        """INSERT idempotente (clave natural run_id+tienda+config+condición+variante)."""
        return ("INSERT OR IGNORE INTO observations (run_id, observed_at, observed_local, store_id, config_id, condition, variant, "
                "price_eur, previous_price_eur, availability, url, query_status, verified, suspicious, currency, title, evidence, note) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)")

    @staticmethod
    def _values(obs: Observation, run_id: str, at: str, local: str, previous: Optional[float]) -> tuple:
        """Valores de una fila para el INSERT."""
        return (run_id, at, local, slugify(obs.store), obs.config_id, obs.condition, obs.variant, obs.price_eur, previous,
                obs.availability, obs.url, obs.query_status, int(obs.verified), int(obs.suspicious), obs.currency, obs.title,
                obs.evidence, obs.note)

    def _unknown_store(self, name: str) -> bool:
        """True si la tienda aún no figura en la tabla stores."""
        return self.conn.execute("SELECT 1 FROM stores WHERE store_id=?", (slugify(name),)).fetchone() is None

    def log_requests(self, run_id: str, records: Iterable[RequestRecord]) -> None:
        """Guarda el registro de peticiones de la ejecución."""
        self.conn.executemany(
            "INSERT INTO request_log (run_id, ts, store_id, url, http, outcome, reason, ms) VALUES (?,?,?,?,?,?,?,?)",
            [(run_id, r.ts, slugify(r.store), r.url, r.http, r.outcome, r.reason, r.ms) for r in records])
        self.conn.commit()

    # ------------------------------------------------------------------ lectura
    def _to_observation(self, row: sqlite3.Row) -> Observation:
        """Fila SQL -> Observation (con el nombre limpio de la tienda)."""
        return Observation(
            store=row["store_name"] or row["store_id"], config_id=row["config_id"], condition=row["condition"], variant=row["variant"],
            price_eur=row["price_eur"], previous_price_eur=row["previous_price_eur"], availability=row["availability"], url=row["url"],
            query_status=row["query_status"], verified=bool(row["verified"]), suspicious=bool(row["suspicious"]),
            currency=row["currency"], title=row["title"], evidence=row["evidence"], note=row["note"], run_id=row["run_id"],
            observed_at=row["observed_at"], observed_local=row["observed_local"])

    def fetch_observations(self, run_id: Optional[str] = None, config_id: Optional[str] = None) -> list[Observation]:
        """Observaciones (todas, o de una ejecución / configuración), en orden cronológico."""
        sql = ("SELECT o.*, s.name AS store_name FROM observations o LEFT JOIN stores s ON s.store_id = o.store_id WHERE 1=1")
        args: list[object] = []
        if run_id:
            sql += " AND o.run_id = ?"
            args.append(run_id)
        if config_id:
            sql += " AND o.config_id = ?"
            args.append(config_id)
        rows = self.conn.execute(sql + " ORDER BY o.observed_at, o.id", args).fetchall()
        return [self._to_observation(r) for r in rows]

    def verified_prices(self, exclude_run: Optional[str] = None) -> list[tuple[str, str, float]]:
        """(config, condición, precio) de todo el histórico verificado, para calcular medianas."""
        rows = self.conn.execute(
            "SELECT config_id, condition, price_eur FROM observations WHERE verified=1 AND suspicious=0 AND price_eur IS NOT NULL "
            "AND run_id != ?", (exclude_run or "",)).fetchall()
        return [(r["config_id"], r["condition"], r["price_eur"]) for r in rows]

    # ------------------------------------------------------------------ respaldo: CSV y copia de la base
    def export_csv(self, path: str) -> int:
        """Exporta TODO el histórico a CSV (respaldo/migración, p. ej. a Drive). Devuelve el nº de filas."""
        observations = self.fetch_observations()
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=CSV_COLUMNS)
            writer.writeheader()
            for obs in observations:
                writer.writerow(self._csv_row(obs))
        return len(observations)

    @staticmethod
    def _csv_row(obs: Observation) -> dict:
        """Observation -> fila CSV."""
        return {"run_id": obs.run_id, "observed_at": obs.observed_at, "observed_local": obs.observed_local, "store": obs.store,
                "config_id": obs.config_id, "condition": obs.condition, "variant": obs.variant,
                "price_eur": "" if obs.price_eur is None else obs.price_eur,
                "previous_price_eur": "" if obs.previous_price_eur is None else obs.previous_price_eur,
                "availability": obs.availability, "url": obs.url, "query_status": obs.query_status, "verified": int(obs.verified),
                "suspicious": int(obs.suspicious), "currency": obs.currency, "title": obs.title, "evidence": obs.evidence, "note": obs.note}

    def import_csv(self, path: str) -> ImportReport:
        """Importa un CSV exportado. Idempotente: la clave natural evita duplicar filas al importar dos veces."""
        report = ImportReport()
        with open(path, encoding="utf-8-sig", newline="") as handle:
            for row in csv.DictReader(handle):
                inserted = self._import_row(row)
                report.inserted += inserted
                report.skipped_duplicates += 1 - inserted
        self.conn.commit()
        return report

    def _import_row(self, row: dict) -> int:
        """Inserta una fila de CSV (crea la ejecución y la tienda si faltan). 1 si se añadió, 0 si ya existía."""
        self.conn.execute("INSERT OR IGNORE INTO runs (run_id, started_at, trigger_kind, status) VALUES (?,?, 'import','imported')",
                          (row["run_id"], row["observed_at"]))
        self.upsert_store(row["store"]) if self._unknown_store(row["store"]) else None
        obs = Observation(
            store=row["store"], config_id=row["config_id"], condition=row["condition"], variant=row["variant"],
            price_eur=_number_or_none(row["price_eur"]), previous_price_eur=_number_or_none(row["previous_price_eur"]),
            availability=row["availability"], url=row["url"], query_status=row["query_status"], verified=row["verified"] == "1",
            suspicious=row.get("suspicious") == "1", currency=row.get("currency") or "EUR", title=row.get("title", ""),
            evidence=row.get("evidence", ""), note=row.get("note", ""))
        cursor = self.conn.execute(self._insert_sql(), self._values(obs, row["run_id"], row["observed_at"], row["observed_local"],
                                                                     obs.previous_price_eur))
        return cursor.rowcount

    def backup_db(self, out_path: str) -> None:
        """Copia consistente del archivo .db (API de copia de SQLite) para guardarla en Drive u otro sitio."""
        Path(out_path).parent.mkdir(parents=True, exist_ok=True)
        target = sqlite3.connect(out_path)
        try:
            self.conn.backup(target)
        finally:
            target.close()

    # ------------------------------------------------------------------ migración del histórico antiguo (Drive)
    def migrate_legacy(self, path: str, catalog: Catalog, canonical_store: Optional[Callable[[str], str]] = None) -> ImportReport:
        """Migra price-history.csv (fecha,producto,tienda,estado,precio,pago_3_veces,verificado).

        Solo los precios NUMÉRICOS con verificado=sí se migran como precios; rangos («1299-1429»), vacíos y precios no
        verificados se guardan como «migración sin precio» (price NULL) para no contaminar las series.
        """
        with open(path, encoding="utf-8-sig", newline="") as handle:
            rows = sorted(csv.DictReader(handle), key=lambda r: r.get("fecha", ""))
        report = ImportReport()
        for row in rows:
            obs, day = self._legacy_observation(row, catalog, canonical_store)
            if obs is None:
                report.unknown += 1
                continue
            run_id, at = "legacy-" + day, day + "T12:00:00Z"
            self.conn.execute("INSERT OR IGNORE INTO runs (run_id, started_at, trigger_kind, status) VALUES (?,?, 'legacy','imported')", (run_id, at))
            if self._unknown_store(obs.store):
                self.upsert_store(obs.store)
            added = self.insert_observations(run_id, [obs], at)
            report.inserted += added
            report.skipped_duplicates += 1 - added
            report.unpriced += int(added and obs.price_eur is None)
        return report

    @staticmethod
    def _legacy_observation(row: dict, catalog: Catalog, canonical: Optional[Callable[[str], str]]) -> tuple[Optional[Observation], str]:
        """Fila antigua -> Observation, o (None, fecha) si el producto no se reconoce."""
        day = (row.get("fecha") or "").strip()[:10]
        condition = (row.get("estado") or "").strip()
        product = row.get("producto", "")
        if condition not in CONDITIONS:
            condition = CONDITION_USED if re.search(r"seg\.? mano", product, re.I) else CONDITION_NEW
        spec = catalog.identify(product, condition)
        if spec is None or not day:
            return None, day
        store_text, variant = (row.get("tienda") or "").strip(), ""
        city = _LEGACY_CITY_RE.match(store_text)
        if city:
            store_text, variant = city.group(1), city.group(2)
        store = canonical(store_text) if canonical else store_text
        variant = variant or LEGACY_DEFAULT_VARIANT.get(slugify(store), "")
        raw_price, verified = (row.get("precio") or "").strip(), (row.get("verificado") or "").strip().lower() in YES_WORDS
        price = parse_number(raw_price) if raw_price else None
        if price is not None and verified:
            return Observation(store=store, config_id=spec.config_id, condition=condition, variant=variant, price_eur=price,
                               query_status=STATUS_OK, verified=True, note="migrado del histórico antiguo"), day
        why = "valor original %r" % raw_price if raw_price else "sin precio en el original"
        return Observation(store=store, config_id=spec.config_id, condition=condition, variant=variant, query_status=STATUS_NOT_FOUND,
                           note="migración sin precio (%s; verificado=%s)" % (why, row.get("verificado", ""))), day

# ====================================================================== tracker.pipeline
"""Pipeline de las 8 etapas: iniciar -> consultar tiendas (aisladas) -> recopilar -> validar/normalizar -> guardar
-> comparar -> informe -> enviar/entregar."""

import datetime as dt
import logging
import os
import sqlite3
import time
from dataclasses import dataclass, field
from typing import Callable, Mapping, Optional

LOG_tracker_pipeline = logging.getLogger("tracker.pipeline")
EXIT_OK, EXIT_FAILURE, EXIT_NO_DATA, EXIT_MAIL_FAILED, EXIT_USAGE = 0, 1, 2, 3, 64


@dataclass
class PipelineOptions:
    """Opciones de una ejecución."""

    db_path: str = ""
    send_mail: bool = True
    dry_run: bool = False
    only: list[str] = field(default_factory=list)
    include_unverified: bool = False
    trigger: str = "manual"
    once_per_day: bool = False                 # una sola ejecución por jornada (Bélgica): repetirla reutiliza la de hoy
    out_dir: str = ""
    fetcher: Optional[Fetcher] = None          # inyectable (pruebas, fixtures)
    sleeper: Optional[Callable[[float], None]] = None
    clock: Optional[Callable[[], dt.datetime]] = None
    smtp_factory: Optional[Callable[..., object]] = None


@dataclass
class PipelineResult:
    """Todo lo que produce una ejecución."""

    run_id: str = ""
    started_at: str = ""
    observations: list[Observation] = field(default_factory=list)
    processing: ProcessingResult = field(default_factory=ProcessingResult)
    summaries: list[StoreSummary] = field(default_factory=list)
    requests: list[RequestRecord] = field(default_factory=list)
    analysis: Optional[Analysis] = None
    report: Optional[Report] = None
    delivery: DeliveryResult = field(default_factory=DeliveryResult)
    exit_code: int = EXIT_OK
    elapsed_s: float = 0.0
    reused: bool = False                       # True: ya había una ejecución completa hoy y no se consultó ninguna tienda


# ---------------------------------------------------------------------- etapa 1
def start_run(options: PipelineOptions) -> tuple[str, str]:
    """Etapa 1: identificador de la ejecución y su instante de inicio (UTC)."""
    now = options.clock() if options.clock else utc_now()
    if options.once_per_day:                   # identificador determinista: la jornada local de Bélgica
        return "run-" + to_brussels(now).strftime("%Y%m%d"), format_utc(now)
    return "run-" + now.strftime("%Y%m%dT%H%M%SZ"), format_utc(now)


# ---------------------------------------------------------------------- etapa 2 y 3
def query_store(scraper: Scraper, ctx: ScrapeContext) -> tuple[list[Observation], StoreSummary]:
    """Consulta UNA tienda aislada: una excepción no afecta a las demás."""
    started, before = time.time(), ctx.http.request_count()
    try:
        rows, error = scraper.run(ctx), ""
    except Exception as exc:  # aislamiento por tienda
        LOG_tracker_pipeline.exception("tienda %s falló", scraper.name)
        rows, error = [Observation(store=scraper.name, config_id=s.config_id, condition=scraper.condition, query_status=STATUS_ERROR,
                                   note="excepción: %r" % exc) for s in ctx.specs], repr(exc)
    summary = StoreSummary(scraper.name, scraper.mode, ctx.http.request_count() - before, round(time.time() - started, 1), error,
                           sorted({r.query_status for r in rows}))
    LOG_tracker_pipeline.info("%s: %d observaciones, %d peticiones, estados %s", scraper.name, len(rows), summary.requests, ",".join(summary.statuses))
    return rows, summary


def collect(scrapers: list[Scraper], ctx: ScrapeContext) -> tuple[list[Observation], list[StoreSummary]]:
    """Etapas 2-3: consulta todas las tiendas y recopila las observaciones."""
    rows: list[Observation] = []
    summaries: list[StoreSummary] = []
    for scraper in scrapers:
        store_rows, summary = query_store(scraper, ctx)
        rows.extend(store_rows)
        summaries.append(summary)
    return rows, summaries


# ---------------------------------------------------------------------- almacenamiento
def open_storage(options: PipelineOptions, config: AppConfig) -> Storage:
    """SQLite persistente; en dry-run se trabaja sobre una copia en memoria (nada se escribe en disco)."""
    path = options.db_path or config.settings.db_path
    if not options.dry_run:
        return Storage(path)
    memory = Storage(":memory:")
    if os.path.exists(path):
        source = sqlite3.connect(path)
        source.backup(memory.conn)
        source.close()
    return memory


def canonical_store_name(config: AppConfig) -> Callable[[str], str]:
    """Función que lleva «Cash Converters BE» -> «Cash Converters» usando los alias de stores.toml."""
    def canonical(name: str) -> str:
        store = config.store_by_name(name)
        return store.name if store else name
    return canonical


def _specs_to_query(config: AppConfig, options: PipelineOptions) -> list[ProductSpec]:
    """Configuraciones a consultar: solo las verificadas salvo --include-unverified."""
    return list(config.catalog) if options.include_unverified else config.catalog.verified()


# ---------------------------------------------------------------------- orquestación
def run_pipeline(config: AppConfig, options: PipelineOptions, env: Optional[Mapping[str, str]] = None) -> PipelineResult:
    """Ejecuta las 8 etapas y devuelve el resultado con el código de salida."""
    env = os.environ if env is None else env
    started = time.time()
    result = PipelineResult()
    result.run_id, result.started_at = start_run(options)
    scrapers = build_scrapers(config, options.only or None)
    storage = open_storage(options, config)
    try:
        existing = storage.completed_run_on(local_date(result.started_at)) if options.once_per_day else None
        if existing:
            _reuse_run(config, options, env, storage, scrapers, existing, result)
        else:
            raw = _query_all(config, options, env, scrapers, result)
            _store_and_report(config, options, env, storage, scrapers, raw, result)
    finally:
        storage.close()
    result.elapsed_s = round(time.time() - started, 1)
    return result


def _query_all(config: AppConfig, options: PipelineOptions, env: Mapping[str, str], scrapers: list[Scraper],
               result: PipelineResult) -> list[Observation]:
    """Etapas 2-3: consulta todas las tiendas con un cliente HTTP respetuoso y recopila las observaciones."""
    http = HttpClient(options.fetcher or curl_fetch, config.settings.min_delay_s, config.settings.time_budget_s,
                      sleeper=options.sleeper or time.sleep)
    ctx = ScrapeContext(http, _specs_to_query(config, options), env)
    LOG_tracker_pipeline.info("ejecución %s: %d tiendas, %d configuraciones", result.run_id, len(scrapers), len(ctx.specs))
    raw, result.summaries = collect(scrapers, ctx)
    result.requests = list(http.log)
    return raw


def _reuse_run(config: AppConfig, options: PipelineOptions, env: Mapping[str, str], storage: Storage, scrapers: list[Scraper],
               existing: str, result: PipelineResult) -> None:
    """Ya hay una ejecución completa hoy: NO se consulta ninguna tienda ni se añade ninguna fila; se regenera el informe."""
    LOG_tracker_pipeline.warning("ya existe la ejecución de hoy (%s): se reutiliza sin consultar tiendas ni añadir filas", existing)
    result.reused, result.run_id = True, existing
    result.observations = storage.fetch_observations(run_id=existing)
    _analyse_report_deliver(config, options, env, storage, scrapers, result)


def _store_and_report(config: AppConfig, options: PipelineOptions, env: Mapping[str, str], storage: Storage,
                      scrapers: list[Scraper], raw: list[Observation], result: PipelineResult) -> None:
    """Etapas 4-5 (validar y guardar de forma atómica) y después 6-8."""
    storage.upsert_products(config.catalog)
    for scraper in scrapers:
        storage.upsert_store(scraper.name, scraper.mode, scraper.config.note)
    medians = history_medians(storage.verified_prices(exclude_run=result.run_id))
    result.processing = process_observations(raw, config.catalog, medians, canonical_store_name(config))      # etapa 4
    result.observations = result.processing.accepted
    storage.save_run(result.run_id, result.started_at, options.trigger, result.observations, result.requests,   # etapa 5
                     format_utc(utc_now()))
    _analyse_report_deliver(config, options, env, storage, scrapers, result)


def _analyse_report_deliver(config: AppConfig, options: PipelineOptions, env: Mapping[str, str], storage: Storage,
                            scrapers: list[Scraper], result: PipelineResult) -> None:
    """Etapas 6-8: comparar con el histórico, generar el informe y entregarlo."""
    history = storage.fetch_observations()                                                                    # etapa 6
    modes = {s.name: s.mode for s in scrapers}
    result.analysis = analyse(history, result.run_id, modes, [c for c in config.catalog.ids()
                                                              if any(o.config_id == c for o in result.observations)])
    run_obs = [o for o in history if o.run_id == result.run_id]
    result.report = build_report(result.analysis, config.catalog, run_obs)                                   # etapa 7
    out_dir = options.out_dir or config.settings.out_dir
    if options.dry_run:                                                                                      # etapa 8
        result.delivery = DeliveryResult(error="dry-run: no se guarda ni se envía")
    else:
        result.delivery = deliver(result.report, env, out_dir, send=options.send_mail,
                                  **({"smtp_factory": options.smtp_factory} if options.smtp_factory else {}))
    result.exit_code = decide_exit_code(result, options)


def decide_exit_code(result: PipelineResult, options: PipelineOptions) -> int:
    """0 correcto; 2 sin ningún precio verificado; 3 el correo no pudo enviarse (informe guardado)."""
    if not any(o.has_verified_price for o in result.observations):
        return EXIT_NO_DATA
    if options.send_mail and not options.dry_run and not result.delivery.sent:
        return EXIT_MAIL_FAILED
    return EXIT_OK

# ====================================================================== tracker.cli
"""Línea de órdenes: python -m tracker run | report | stats | migrate-legacy | export-csv | import-csv | backup | catalog."""

import argparse
import json
import logging
import os
import sys
from pathlib import Path
from typing import Optional, Sequence

LOG_tracker_cli = logging.getLogger("tracker.cli")


def add_common_options(parser: argparse.ArgumentParser, default: object) -> None:
    """Opciones comunes a todos los subcomandos (--config-dir, --db, -v)."""
    parser.add_argument("--config-dir", default=default, help="carpeta con products.toml y stores.toml (por defecto ./config o TRACKER_CONFIG_DIR)")
    parser.add_argument("--db", default=default, help="archivo SQLite (por defecto TRACKER_DB o data/prices.db)")
    parser.add_argument("-v", "--verbose", action="store_const", const=True, default=default if default is argparse.SUPPRESS else False,
                        help="logs detallados")


def build_parser() -> argparse.ArgumentParser:
    """Define los subcomandos y opciones."""
    parser = argparse.ArgumentParser(prog="tracker", description="Seguimiento diario de precios de MacBook en tiendas belgas.")
    parser.add_argument("--version", action="version", version="tracker " + __version__)
    add_common_options(parser, None)
    shared = argparse.ArgumentParser(add_help=False)          # las mismas opciones valen antes o después del subcomando
    add_common_options(shared, argparse.SUPPRESS)
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", parents=[shared], help="consulta las tiendas, guarda, compara, genera el informe y lo envía")
    run.add_argument("--no-mail", action="store_true", help="no enviar correo (el informe se guarda en out/)")
    run.add_argument("--only", help="tiendas separadas por comas (p. ej. apple,coolblue)")
    run.add_argument("--dry-run", action="store_true", help="ejecuta todo menos guardar en la base, escribir en out/ y enviar")
    run.add_argument("--include-unverified", action="store_true", help="consulta también las configuraciones sin verificar")
    run.add_argument("--fixtures", help="manifiesto JSON de HTML guardado: ejecuta SIN red (pruebas/demostración)")
    run.add_argument("--trigger", default="manual", help="origen de la ejecución (manual, cron, github-actions...)")
    run.add_argument("--out-dir", help="carpeta del informe (por defecto out/)")
    run.add_argument("--once-per-day", action="store_true",
                     help="una sola ejecución por jornada de Bélgica: si ya hay una completa hoy, no consulta tiendas ni añade filas (solo regenera el informe)")
    report = sub.add_parser("report", parents=[shared], help="regenera el informe de una ejecución guardada")
    report.add_argument("--run-id", help="ejecución (por defecto la última)")
    report.add_argument("--format", choices=("md", "html", "both"), default="md")
    report.add_argument("--save", action="store_true", help="guarda también en out/")
    stats = sub.add_parser("stats", parents=[shared], help="estadísticas históricas de una configuración")
    stats.add_argument("--config", required=True, help="config_id, p. ej. mba-13-m5-16-512")
    legacy = sub.add_parser("migrate-legacy", parents=[shared], help="migra el price-history.csv antiguo (Drive)")
    legacy.add_argument("file")
    for name, helptext in (("export-csv", "exporta el histórico completo a CSV (respaldo)"), ("import-csv", "importa un CSV exportado (idempotente)")):
        sub.add_parser(name, parents=[shared], help=helptext).add_argument("file")
    backup = sub.add_parser("backup", parents=[shared], help="copia de seguridad: .db y/o CSV (para Drive u otro almacenamiento)")
    backup.add_argument("--out", required=True, help="archivo .db, archivo .csv o carpeta (genera ambos)")
    check = sub.add_parser("db-check", parents=[shared], help="comprueba un archivo .db (integridad, esquema, filas); código 0 válido, 1 no")
    check.add_argument("file")
    check.add_argument("--min-rows", type=int, default=0, help="falla si tiene menos observaciones (protege contra subir una copia más pobre)")
    gname = sub.add_parser("generation-name", parents=[shared], help="imprime el nombre que debe tener la copia de esta base en Drive")
    gname.add_argument("file")
    gorder = sub.add_parser("generation-order", parents=[shared], help="ordena títulos de copias de Drive de más a menos preferible para restaurar")
    gorder.add_argument("titles", nargs="*")
    merge = sub.add_parser("merge-db", parents=[shared], help="incorpora a la base las filas de otra .db sin duplicar")
    merge.add_argument("file")
    sub.add_parser("mail-test", parents=[shared], help="envía un correo de prueba con las variables SMTP_* y MAIL_TO del entorno")
    sub.add_parser("catalog", parents=[shared], help="lista las configuraciones del catálogo y su estado de verificación")
    return parser


def setup_logging(verbose: bool) -> None:
    """Logs a stderr con hora."""
    logging.basicConfig(level=logging.DEBUG if verbose else logging.INFO, stream=sys.stderr,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s", datefmt="%H:%M:%S")


def _db_path(args: argparse.Namespace, config: AppConfig) -> str:
    """Ruta de la base: --db > TRACKER_DB > stores.toml."""
    return args.db or config.settings.db_path


# ---------------------------------------------------------------------- run
def print_run_summary(result: PipelineResult) -> None:
    """Resumen en texto de la ejecución (tienda, peticiones, estados) y de los precios leídos."""
    print("ejecución %s · %.0f s · %d peticiones" % (result.run_id, result.elapsed_s, len(result.requests)))
    for s in result.summaries:
        print("  [%-16s] peticiones=%-3d %5.1fs estados=%s %s" % (s.store, s.requests, s.seconds, ",".join(s.statuses), s.error))
    print("%-16s %-20s %-12s %10s %-10s %-24s %-5s %s" % ("tienda", "config", "condición", "precio", "stock", "estado", "verif", "variante"))
    for o in result.observations:
        print("%-16s %-20s %-12s %10s %-10s %-24s %-5s %s" % (o.store, o.config_id, o.condition, "" if o.price_eur is None else eur(o.price_eur),
                                                              o.availability, o.query_status, "sí" if o.verified else "no", o.variant))
    for rej in result.processing.rejected:
        print("  descartada: %s" % rej.reason)
    if result.reused:
        print("REUTILIZADA: ya existía la ejecución completa de hoy; no se consultó ninguna tienda ni se añadió ninguna fila")
    print("informe: %s" % ", ".join(result.delivery.saved_paths or ["(no guardado)"]), result.delivery.error)


def cmd_run(args: argparse.Namespace, config: AppConfig) -> int:
    """Subcomando run."""
    only = [o for o in (args.only or "").split(",") if o.strip()]
    bad = unknown_only(config, only)
    if bad:
        print("tienda(s) desconocida(s) en --only: %s" % ", ".join(bad), file=sys.stderr)
        return EXIT_USAGE
    options = PipelineOptions(db_path=_db_path(args, config), send_mail=not args.no_mail, dry_run=args.dry_run, only=only,
                              include_unverified=args.include_unverified, trigger=args.trigger, out_dir=args.out_dir or "",
                              once_per_day=args.once_per_day)
    if args.fixtures:
        options.fetcher, options.sleeper = ManifestFetcher(args.fixtures), lambda seconds: None
    result = run_pipeline(config, options, os.environ)
    print_run_summary(result)
    if args.dry_run and result.report:
        print("\n" + result.report.markdown)
    return result.exit_code


# ---------------------------------------------------------------------- report / stats
def cmd_report(args: argparse.Namespace, config: AppConfig) -> int:
    """Subcomando report: regenera el informe desde la base."""
    storage = Storage(_db_path(args, config))
    try:
        run_id = args.run_id or storage.latest_run_id()
        if not run_id:
            print("la base de datos no tiene ejecuciones", file=sys.stderr)
            return EXIT_FAILURE
        history = storage.fetch_observations()
        modes = {s.name: s.mode for s in config.stores.values() if s.enabled}
        analysis = analyse(history, run_id, modes, [c for c in config.catalog.ids() if any(o.config_id == c and o.run_id == run_id for o in history)])
        report = build_report(analysis, config.catalog, [o for o in history if o.run_id == run_id])
    finally:
        storage.close()
    if args.save:
        print("guardado: " + ", ".join(save_report(report, config.settings.out_dir)), file=sys.stderr)
    if args.format in ("md", "both"):
        print(report.markdown)
    if args.format in ("html", "both"):
        print(report.html)
    return EXIT_OK


def cmd_stats(args: argparse.Namespace, config: AppConfig) -> int:
    """Subcomando stats: mínimo, máximo, media y ventanas 7/30 días por serie (nuevo y segunda mano separados)."""
    storage = Storage(_db_path(args, config))
    try:
        history = storage.fetch_observations(config_id=args.config)
    finally:
        storage.close()
    if not history:
        print("sin datos para %s" % args.config, file=sys.stderr)
        return EXIT_FAILURE
    today = local_day(history[-1])
    for condition in CONDITIONS:
        keys = sorted({o.series_key for o in history if o.condition == condition})
        print("== %s · %s (hasta %s) ==" % (args.config, condition, short_date(today)))
        for key in keys:
            points = verified_points(history, key)
            stats = make_stats([p.price_eur for p in points if p.price_eur is not None])
            if stats is None:
                continue
            w7, w30 = window(points, 7, today), window(points, 30, today)
            print("  %-16s %-22s n=%-3d mín %-10s máx %-10s media %-10s 7d %s 30d %s" % (
                key[0], key[3] or "-", stats.n, eur(stats.minimum), eur(stats.maximum), eur(stats.mean),
                eur(w7.change_eur) if w7.stats else "—", eur(w30.change_eur) if w30.stats else "—"))
    return EXIT_OK


# ---------------------------------------------------------------------- datos
def cmd_data(args: argparse.Namespace, config: AppConfig) -> int:
    """Subcomandos de migración, importación, exportación y copia de seguridad."""
    storage = Storage(_db_path(args, config))
    try:
        storage.upsert_products(config.catalog)
        if args.command == "migrate-legacy":
            rep = storage.migrate_legacy(args.file, config.catalog, canonical_store_name(config))
            print("migrado: %d filas (%d sin precio), %d duplicadas, %d no reconocidas" % (rep.inserted, rep.unpriced, rep.skipped_duplicates, rep.unknown))
        elif args.command == "export-csv":
            print("exportadas %d filas a %s" % (storage.export_csv(args.file), args.file))
        elif args.command == "import-csv":
            rep = storage.import_csv(args.file)
            print("importadas %d filas nuevas, %d ya existían" % (rep.inserted, rep.skipped_duplicates))
        elif args.command == "backup":
            return _backup(storage, args.out)
    finally:
        storage.close()
    return EXIT_OK


def _backup(storage: Storage, out: str) -> int:
    """Copia .db y/o CSV según la extensión de --out (una carpeta genera ambos)."""
    target = Path(out)
    if target.suffix == ".db":
        storage.backup_db(out)
        print("copia de la base: %s" % out)
    elif target.suffix == ".csv":
        print("exportadas %d filas a %s" % (storage.export_csv(out), out))
    else:
        target.mkdir(parents=True, exist_ok=True)
        storage.backup_db(str(target / "prices-backup.db"))
        print("copia: %s y %s (%d filas)" % (target / "prices-backup.db", target / "observations.csv", storage.export_csv(str(target / "observations.csv"))))
    return EXIT_OK


def cmd_db_check(args: argparse.Namespace, config: AppConfig) -> int:
    """Subcomando db-check: imprime una línea JSON y devuelve 0 solo si el archivo es una base válida con suficientes filas."""
    check = inspect_db(args.file)
    ok = check.ok and check.rows >= args.min_rows
    error = check.error or ("%d filas < mínimo %d" % (check.rows, args.min_rows) if not ok else "")
    print(json.dumps({"ok": ok, "rows": check.rows, "runs": check.runs, "last_observed_at": check.last_observed_at, "error": error},
                     ensure_ascii=False))
    return EXIT_OK if ok else EXIT_FAILURE


def cmd_generation_name(args: argparse.Namespace, config: AppConfig) -> int:
    """Subcomando generation-name: nombre de la copia (con hora UTC y nº de filas). Falla si la base no es válida."""

    check = inspect_db(args.file)
    if not check.ok:
        print("base no válida: %s" % check.error, file=sys.stderr)
        return EXIT_FAILURE
    print(generation_name(check.rows, utc_now().strftime("%Y%m%dT%H%M%SZ")))
    return EXIT_OK


def cmd_generation_order(args: argparse.Namespace, config: AppConfig) -> int:
    """Subcomando generation-order: un título por línea, el mejor candidato primero."""
    for title in generation_order(args.titles):
        print(title)
    return EXIT_OK


def cmd_merge_db(args: argparse.Namespace, config: AppConfig) -> int:
    """Subcomando merge-db: fusiona otra base en la principal (idempotente)."""
    check = inspect_db(args.file)
    if not check.ok:
        print("no se fusiona: %s" % check.error, file=sys.stderr)
        return EXIT_FAILURE
    storage = Storage(_db_path(args, config))
    try:
        report = storage.merge_db(args.file)
    finally:
        storage.close()
    print("fusionadas %d filas nuevas, %d ya existían" % (report.inserted, report.skipped_duplicates))
    return EXIT_OK


def cmd_mail_test(args: argparse.Namespace, config: AppConfig) -> int:
    """Subcomando mail-test: manda un correo de prueba (texto + HTML con tabla, enlace y gráfico) para validar el SMTP real."""

    ok, detail = send_test_mail(os.environ)
    print(detail)
    return EXIT_OK if ok else EXIT_FAILURE


def cmd_catalog(args: argparse.Namespace, config: AppConfig) -> int:
    """Subcomando catalog: configuraciones y su estado de verificación."""
    for spec in config.catalog:
        print("%-22s %-11s verificada=%s  %s" % (spec.config_id, spec.status, spec.verified_on or "-", spec.display_name))
        print("    %s" % spec.availability_note)
    return EXIT_OK


COMMANDS = {"run": cmd_run, "report": cmd_report, "stats": cmd_stats, "catalog": cmd_catalog, "migrate-legacy": cmd_data,
            "export-csv": cmd_data, "import-csv": cmd_data, "backup": cmd_data, "db-check": cmd_db_check, "merge-db": cmd_merge_db, "generation-name": cmd_generation_name,
            "generation-order": cmd_generation_order,
            "mail-test": cmd_mail_test}


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Punto de entrada. Códigos: 0 ok, 1 error, 2 sin datos verificados, 3 correo no enviado, 64 uso incorrecto."""
    args = build_parser().parse_args(argv)
    setup_logging(args.verbose)
    try:
        config = load_config(args.config_dir)
        return COMMANDS[args.command](args, config)
    except Exception:
        LOG_tracker_cli.exception("error inesperado")
        return EXIT_FAILURE


if __name__ == "__main__":
    raise SystemExit(main())
