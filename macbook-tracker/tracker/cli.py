"""Línea de órdenes: python -m tracker run | report | stats | migrate-legacy | export-csv | import-csv | backup | catalog."""
from __future__ import annotations

import argparse
import logging
import os
import sys
from pathlib import Path
from typing import Optional, Sequence

from tracker import __version__
from tracker.analysis import analyse, local_day, make_stats, verified_points, window
from tracker.config import AppConfig, load_config
from tracker.mailer import save_report
from tracker.models import CONDITIONS
from tracker.net.offline import ManifestFetcher
from tracker.pipeline import (EXIT_FAILURE, EXIT_OK, EXIT_USAGE, PipelineOptions, PipelineResult, canonical_store_name, run_pipeline)
from tracker.report import build_report, eur, short_date
from tracker.scrapers.registry import unknown_only
from tracker.storage import Storage

LOG = logging.getLogger("tracker.cli")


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
    print("informe: %s" % ", ".join(result.delivery.saved_paths or ["(no guardado)"]), result.delivery.error)


def cmd_run(args: argparse.Namespace, config: AppConfig) -> int:
    """Subcomando run."""
    only = [o for o in (args.only or "").split(",") if o.strip()]
    bad = unknown_only(config, only)
    if bad:
        print("tienda(s) desconocida(s) en --only: %s" % ", ".join(bad), file=sys.stderr)
        return EXIT_USAGE
    options = PipelineOptions(db_path=_db_path(args, config), send_mail=not args.no_mail, dry_run=args.dry_run, only=only,
                              include_unverified=args.include_unverified, trigger=args.trigger, out_dir=args.out_dir or "")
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


def cmd_catalog(args: argparse.Namespace, config: AppConfig) -> int:
    """Subcomando catalog: configuraciones y su estado de verificación."""
    for spec in config.catalog:
        print("%-22s %-11s verificada=%s  %s" % (spec.config_id, spec.status, spec.verified_on or "-", spec.display_name))
        print("    %s" % spec.availability_note)
    return EXIT_OK


COMMANDS = {"run": cmd_run, "report": cmd_report, "stats": cmd_stats, "catalog": cmd_catalog, "migrate-legacy": cmd_data,
            "export-csv": cmd_data, "import-csv": cmd_data, "backup": cmd_data}


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Punto de entrada. Códigos: 0 ok, 1 error, 2 sin datos verificados, 3 correo no enviado, 64 uso incorrecto."""
    args = build_parser().parse_args(argv)
    setup_logging(args.verbose)
    try:
        config = load_config(args.config_dir)
        return COMMANDS[args.command](args, config)
    except Exception:
        LOG.exception("error inesperado")
        return EXIT_FAILURE
