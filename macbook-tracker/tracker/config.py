"""Carga de configuración (config/products.toml y config/stores.toml), separada de la lógica.

Orden de búsqueda de la carpeta de configuración: --config-dir / TRACKER_CONFIG_DIR, ./config,
junto al paquete y, por último, la copia embebida (cuando se ejecuta desde tracker_bundle.py).
"""
from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping, Optional

from tracker.embedded import EMBEDDED_CONFIG
from tracker.products import Catalog, catalog_from_dict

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
