"""Fetcher sin red para pruebas y demostraciones: sirve HTML guardado según un manifiesto JSON.

Manifiesto: {"https://sitio/ruta": {"file": "ruta/relativa.html[.gz]", "code": 200}, ...}.
Una URL que no figura en el manifiesto responde HTTP 404 (nunca sale a internet).
"""
from __future__ import annotations

import gzip
import json
from pathlib import Path
from typing import Union

from tracker.net.http import RawFetch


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
