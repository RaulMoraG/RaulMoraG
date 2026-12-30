"""Paquete de pruebas. Añade tests/ al path para importar `support` con unittest y pytest."""
import sys
from pathlib import Path

HERE = str(Path(__file__).resolve().parent)
if HERE not in sys.path:
    sys.path.insert(0, HERE)
