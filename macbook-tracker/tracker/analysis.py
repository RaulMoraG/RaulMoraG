"""Análisis de precios: comparación con el histórico, variaciones, ventanas de 7/30 días y oportunidades.

Reglas de honestidad: «día anterior» = ejecución anterior CON lectura verificada de esa serie (se indica su fecha);
nunca se presenta un dato antiguo como actual; nuevo y segunda mano se analizan SIEMPRE por separado.
"""
from __future__ import annotations

import datetime as dt
import statistics
from dataclasses import dataclass, field
from typing import Mapping, Optional, Sequence

from tracker.models import (AVAIL_OUT_OF_STOCK, CONDITIONS, Observation, STATUS_BLOCKED, STATUS_ERROR, STATUS_LINK_ONLY,
                            STATUS_MAINTENANCE, STATUS_NOT_FOUND, STATUS_OK, STATUS_PENDING, STATUS_PENDING_OFFICIAL)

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
