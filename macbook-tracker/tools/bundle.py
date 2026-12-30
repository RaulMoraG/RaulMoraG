#!/usr/bin/env python3
"""Genera dist/tracker_bundle.py: UN archivo autoejecutable con todo el paquete `tracker` y la configuración embebida.

Sirve para entregar el código a un entorno efímero (p. ej. la tarea programada en la nube) sin copiar carpetas.
Uso:  python tools/bundle.py [--out dist/tracker_bundle.py]
      python tracker_bundle.py run --no-mail            (mismos subcomandos que `python -m tracker`)
Sin dependencias externas (solo biblioteca estándar).
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PACKAGE = ROOT / "tracker"
CONFIG_FILES = ("products.toml", "stores.toml")
INTERNAL_IMPORT = re.compile(r"^\s*(?:from\s+tracker(?:\.[\w.]+)?\s+import\s+(?:\((?:.|\n)*?\)|[^\n]*)|import\s+tracker[\w.]*[^\n]*)\n?", re.M)
FUTURE_IMPORT = re.compile(r"^from __future__ import [^\n]*\n", re.M)
TOP_LEVEL_NAME = re.compile(r"^(?:def|class)\s+(\w+)|^([A-Za-z_]\w*)\s*(?::[^=\n]+)?=", re.M)
FROM_IMPORT = re.compile(r"^\s*from\s+tracker(?:\.([\w.]+))?\s+import", re.M)


def module_name(path: Path) -> str:
    """Nombre punteado: tracker/net/http.py -> tracker.net.http."""
    parts = list(path.relative_to(ROOT).with_suffix("").parts)
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def discover() -> dict[str, Path]:
    """Módulos del paquete (sin __main__ ni __init__ vacíos)."""
    found = {}
    for path in sorted(PACKAGE.rglob("*.py")):
        if path.name == "__main__.py":
            continue
        if path.name == "__init__.py" and path.parent != PACKAGE:
            continue
        found[module_name(path)] = path
    return found


def dependencies(name: str, text: str, modules: dict[str, Path]) -> list[str]:
    """Módulos internos de los que depende `name`."""
    deps = []
    for match in FROM_IMPORT.finditer(text):
        target = "tracker" + ("." + match.group(1) if match.group(1) else "")
        if target in modules and target != name:
            deps.append(target)
    return deps


def order(modules: dict[str, Path]) -> list[str]:
    """Orden topológico (primero lo que no depende de nada)."""
    texts = {name: path.read_text(encoding="utf-8") for name, path in modules.items()}
    done: list[str] = []
    visiting: set[str] = set()

    def visit(name: str) -> None:
        if name in done:
            return
        if name in visiting:
            raise SystemExit("dependencia circular en %s" % name)
        visiting.add(name)
        for dep in dependencies(name, texts[name], modules):
            visit(dep)
        visiting.discard(name)
        done.append(name)

    for name in modules:
        visit(name)
    return done


def embedded_module() -> str:
    """Contenido de tracker.embedded con los TOML de config/ dentro."""
    data = {name: (ROOT / "config" / name).read_text(encoding="utf-8") for name in CONFIG_FILES}
    return '"""Configuración embebida por tools/bundle.py."""\nEMBEDDED_CONFIG = %r\n' % data


def transform(name: str, path: Path) -> str:
    """Quita imports internos y `from __future__`, y da a cada LOG un nombre propio."""
    text = embedded_module() if name == "tracker.embedded" else path.read_text(encoding="utf-8")
    text = FUTURE_IMPORT.sub("", text)
    text = INTERNAL_IMPORT.sub("", text)
    suffix = "_" + re.sub(r"\W", "_", name)
    return re.sub(r"\bLOG\b", "LOG" + suffix, text)


def check_collisions(chunks: dict[str, str]) -> None:
    """Falla si dos módulos definen el mismo nombre de nivel superior (se pisarían en el archivo único)."""
    seen: dict[str, str] = {}
    for name, text in chunks.items():
        for match in TOP_LEVEL_NAME.finditer(text):
            symbol = match.group(1) or match.group(2)
            if symbol in seen and seen[symbol] != name and not symbol.startswith("__"):
                raise SystemExit("nombre duplicado %r en %s y %s: renómbralo para poder generar el bundle" % (symbol, seen[symbol], name))
            seen[symbol] = name


def build() -> str:
    """Texto completo del bundle."""
    modules = discover()
    chunks = {name: transform(name, modules[name]) for name in order(modules)}
    check_collisions(chunks)
    header = ('#!/usr/bin/env python3\n"""tracker_bundle.py: seguimiento de precios de MacBook en un solo archivo (generado por tools/bundle.py).\n'
              'NO editar a mano: modificar el paquete tracker/ y volver a generar."""\nfrom __future__ import annotations\n\n')
    body = "".join("\n# ====================================================================== %s\n%s" % (name, chunks[name]) for name in chunks)
    return header + body + '\n\nif __name__ == "__main__":\n    raise SystemExit(main())\n'


def main() -> int:
    """Escribe el bundle."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", default=str(ROOT / "dist" / "tracker_bundle.py"))
    args = parser.parse_args()
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(build(), encoding="utf-8")
    out.chmod(0o755)
    print("generado %s (%d líneas)" % (out, out.read_text(encoding="utf-8").count("\n")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
