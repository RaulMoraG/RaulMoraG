#!/usr/bin/env python3
"""Compatibilidad: el monolito antiguo fue sustituido por el paquete `tracker`. Equivale a `python -m tracker run --no-mail`."""
import sys

from tracker.cli import main

if __name__ == "__main__":
    raise SystemExit(main(["run", "--no-mail", *sys.argv[1:]]))
