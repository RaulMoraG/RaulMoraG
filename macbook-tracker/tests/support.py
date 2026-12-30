"""Ayudas comunes de las pruebas: configuración real, fetcher de fixtures y constructores de observaciones."""
from __future__ import annotations

import datetime as dt
from pathlib import Path

from tracker.config import AppConfig, load_config
from tracker.models import CONDITION_NEW, Observation
from tracker.net.http import HttpClient
from tracker.net.offline import ManifestFetcher
from tracker.scrapers.base import ScrapeContext
from tracker.timeutil import format_local, format_utc

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "tests" / "fixtures"
MANIFEST = FIXTURES / "manifest.json"
AIR, PRO_M6, PRO_M5 = "mba-13-m5-16-512", "mbp-14-m6-16-1024", "mbp-14-m5-16-1024"


def load_cfg() -> AppConfig:
    """Configuración real del proyecto (config/*.toml)."""
    return load_config(str(ROOT / "config"), {})


def fixture_client(overrides: dict | None = None) -> tuple[HttpClient, ManifestFetcher]:
    """Cliente HTTP sin red y sin esperas que sirve los HTML guardados."""
    fetcher = ManifestFetcher(MANIFEST)
    if overrides:
        fetcher.entries = {**fetcher.entries, **overrides}
    return HttpClient(fetcher, 1.5, 480, sleeper=lambda s: None), fetcher


def fixture_ctx(cfg: AppConfig | None = None, overrides: dict | None = None) -> tuple[ScrapeContext, ManifestFetcher]:
    """Contexto de scraping con todas las configuraciones verificadas."""
    cfg = cfg or load_cfg()
    http, fetcher = fixture_client(overrides)
    return ScrapeContext(http, cfg.catalog.verified(), {}), fetcher


def obs(store: str = "Coolblue", config_id: str = AIR, price: float | None = 1339.0, *, condition: str = CONDITION_NEW, variant: str = "",
        verified: bool | None = None, status: str | None = None, day: str = "2026-12-30", availability: str = "InStock",
        run_id: str | None = None, **extra) -> Observation:
    """Observación sintética con fecha local (12:00 UTC del día indicado) y run_id derivado del día."""
    moment = dt.datetime.fromisoformat(day + "T12:00:00+00:00")
    has_price = price is not None
    return Observation(
        store=store, config_id=config_id, condition=condition, variant=variant, price_eur=price, availability=availability,
        url="https://example.test/%s/%s" % (store.lower().replace(" ", ""), config_id), query_status=status or ("ok" if has_price else "not_found"),
        verified=has_price if verified is None else verified, title=extra.pop("title", ""), run_id=run_id or "run-" + day,
        observed_at=format_utc(moment), observed_local=format_local(moment), **extra)


def by_variant(rows: list[Observation]) -> dict[str, Observation]:
    """Índice de observaciones por variante."""
    return {r.variant: r for r in rows}
