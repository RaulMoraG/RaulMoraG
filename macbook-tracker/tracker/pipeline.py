"""Pipeline de las 8 etapas: iniciar -> consultar tiendas (aisladas) -> recopilar -> validar/normalizar -> guardar
-> comparar -> informe -> enviar/entregar."""
from __future__ import annotations

import datetime as dt
import logging
import os
import sqlite3
import time
from dataclasses import dataclass, field
from typing import Callable, Mapping, Optional

from tracker.analysis import Analysis, analyse
from tracker.config import AppConfig
from tracker.mailer import DeliveryResult, deliver
from tracker.models import (Observation, ProductSpec, RequestRecord, STATUS_ERROR, StoreSummary)
from tracker.net.http import Fetcher, HttpClient, curl_fetch
from tracker.processing import ProcessingResult, history_medians, process_observations
from tracker.report import Report, build_report
from tracker.scrapers.base import ScrapeContext, Scraper
from tracker.scrapers.registry import build_scrapers
from tracker.storage import Storage
from tracker.timeutil import format_utc, utc_now

LOG = logging.getLogger("tracker.pipeline")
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


# ---------------------------------------------------------------------- etapa 1
def start_run(options: PipelineOptions) -> tuple[str, str]:
    """Etapa 1: identificador de la ejecución y su instante de inicio (UTC)."""
    now = options.clock() if options.clock else utc_now()
    return "run-" + now.strftime("%Y%m%dT%H%M%SZ"), format_utc(now)


# ---------------------------------------------------------------------- etapa 2 y 3
def query_store(scraper: Scraper, ctx: ScrapeContext) -> tuple[list[Observation], StoreSummary]:
    """Consulta UNA tienda aislada: una excepción no afecta a las demás."""
    started, before = time.time(), ctx.http.request_count()
    try:
        rows, error = scraper.run(ctx), ""
    except Exception as exc:  # aislamiento por tienda
        LOG.exception("tienda %s falló", scraper.name)
        rows, error = [Observation(store=scraper.name, config_id=s.config_id, condition=scraper.condition, query_status=STATUS_ERROR,
                                   note="excepción: %r" % exc) for s in ctx.specs], repr(exc)
    summary = StoreSummary(scraper.name, scraper.mode, ctx.http.request_count() - before, round(time.time() - started, 1), error,
                           sorted({r.query_status for r in rows}))
    LOG.info("%s: %d observaciones, %d peticiones, estados %s", scraper.name, len(rows), summary.requests, ",".join(summary.statuses))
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
    fetcher = options.fetcher or curl_fetch
    http = HttpClient(fetcher, config.settings.min_delay_s, config.settings.time_budget_s,
                      sleeper=options.sleeper or time.sleep)
    ctx = ScrapeContext(http, _specs_to_query(config, options), env)
    LOG.info("ejecución %s: %d tiendas, %d configuraciones", result.run_id, len(scrapers), len(ctx.specs))
    raw, result.summaries = collect(scrapers, ctx)
    result.requests = list(http.log)
    storage = open_storage(options, config)
    try:
        _store_and_report(config, options, env, storage, scrapers, raw, result)
    finally:
        storage.close()
    result.elapsed_s = round(time.time() - started, 1)
    return result


def _store_and_report(config: AppConfig, options: PipelineOptions, env: Mapping[str, str], storage: Storage,
                      scrapers: list[Scraper], raw: list[Observation], result: PipelineResult) -> None:
    """Etapas 4-8 con la base de datos ya abierta."""
    storage.upsert_products(config.catalog)
    for scraper in scrapers:
        storage.upsert_store(scraper.name, scraper.mode, scraper.config.note)
    medians = history_medians(storage.verified_prices(exclude_run=result.run_id))
    result.processing = process_observations(raw, config.catalog, medians, canonical_store_name(config))      # etapa 4
    result.observations = result.processing.accepted
    storage.start_run(result.run_id, result.started_at, options.trigger)                                      # etapa 5
    storage.insert_observations(result.run_id, result.observations, result.started_at)
    storage.log_requests(result.run_id, result.requests)
    storage.finish_run(result.run_id, format_utc(utc_now()), "ok", "")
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
