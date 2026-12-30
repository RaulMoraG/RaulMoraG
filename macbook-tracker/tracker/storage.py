"""Almacenamiento histórico en SQLite (base de datos PRINCIPAL; un archivo .db persistente).

La tabla `observations` es inmutable: disparadores impiden UPDATE y DELETE. Import/export CSV y copias
`backup` son solo respaldo y migración, no parte del flujo diario.
"""
from __future__ import annotations

import csv
import logging
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Optional

from tracker.models import (CONDITIONS, CONDITION_NEW, CONDITION_USED, Observation, ProductSpec, RequestRecord,
                            STATUS_NOT_FOUND, STATUS_OK)
from tracker.parsing import parse_number
from tracker.products import Catalog
from tracker.timeutil import format_local, format_utc, local_date, parse_utc

LOG = logging.getLogger("tracker.storage")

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
