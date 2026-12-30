"""Permite ejecutar pytest desde cualquier carpeta: añade la raíz del proyecto al path."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
for entry in (str(ROOT), str(ROOT / "tests")):
    if entry not in sys.path:
        sys.path.insert(0, entry)
