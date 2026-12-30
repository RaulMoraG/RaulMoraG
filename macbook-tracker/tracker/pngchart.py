"""Gráficos de líneas en PNG sin dependencias (solo zlib y struct).

Existen porque Gmail, Outlook y la mayoría de clientes de correo NO muestran SVG en línea; un PNG incrustado (cid:) sí se ve.
El gráfico va sin texto (no hay tipografía sin librerías): los valores mínimo/máximo, las fechas y la leyenda de colores los
escribe el HTML alrededor de la imagen.
"""
from __future__ import annotations

import struct
import zlib
from typing import Sequence

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
WHITE, BORDER, GRID = (255, 255, 255), (208, 215, 222), (225, 228, 232)
ChartSeries = tuple[str, Sequence[tuple[int, float]]]      # (color "#rrggbb", [(día ordinal, precio)])


def hex_to_rgb(color: str) -> tuple[int, int, int]:
    """«#1a7f37» -> (26, 127, 55)."""
    text = color.lstrip("#")
    return int(text[0:2], 16), int(text[2:4], 16), int(text[4:6], 16)


class PngCanvas:
    """Lienzo RGB con las pocas primitivas que hacen falta: línea gruesa, punto, línea horizontal y borde."""

    def __init__(self, width: int, height: int, background: tuple[int, int, int] = WHITE) -> None:
        self.width, self.height = width, height
        self.pixels = bytearray(bytes(background) * (width * height))

    def put(self, x: int, y: int, color: tuple[int, int, int]) -> None:
        """Pinta un píxel (fuera del lienzo se ignora)."""
        if 0 <= x < self.width and 0 <= y < self.height:
            index = (y * self.width + x) * 3
            self.pixels[index:index + 3] = bytes(color)

    def disc(self, cx: float, cy: float, radius: float, color: tuple[int, int, int]) -> None:
        """Círculo relleno."""
        for y in range(int(cy - radius) - 1, int(cy + radius) + 2):
            for x in range(int(cx - radius) - 1, int(cx + radius) + 2):
                if (x - cx) ** 2 + (y - cy) ** 2 <= radius * radius:
                    self.put(x, y, color)

    def line(self, x0: float, y0: float, x1: float, y1: float, color: tuple[int, int, int], radius: float = 1.0) -> None:
        """Segmento grueso: discos a lo largo del trazo (suficiente para una serie diaria)."""
        steps = max(int(max(abs(x1 - x0), abs(y1 - y0))), 1)
        for step in range(steps + 1):
            fraction = step / steps
            self.disc(x0 + (x1 - x0) * fraction, y0 + (y1 - y0) * fraction, radius, color)

    def hline(self, y: int, x0: int, x1: int, color: tuple[int, int, int]) -> None:
        """Línea horizontal de 1 px."""
        for x in range(x0, x1 + 1):
            self.put(x, y, color)

    def border(self, color: tuple[int, int, int]) -> None:
        """Marco de 1 px."""
        for x in range(self.width):
            self.put(x, 0, color)
            self.put(x, self.height - 1, color)
        for y in range(self.height):
            self.put(0, y, color)
            self.put(self.width - 1, y, color)

    def to_png(self) -> bytes:
        """Codifica el lienzo como PNG (8 bits, RGB, sin entrelazado)."""
        stride = self.width * 3
        raw = b"".join(b"\x00" + bytes(self.pixels[y * stride:(y + 1) * stride]) for y in range(self.height))

        def chunk(kind: bytes, data: bytes) -> bytes:
            body = kind + data
            return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)

        header = struct.pack(">IIBBBBB", self.width, self.height, 8, 2, 0, 0, 0)
        return PNG_SIGNATURE + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b"")


def render_line_chart_png(series: Sequence[ChartSeries], first_day: int, last_day: int, width: int = 560, height: int = 190) -> bytes:
    """Gráfico de evolución: una línea con puntos por serie, rejilla en el mínimo y el máximo global.

    `first_day` y `last_day` son días ordinales (date.toordinal) y fijan el eje horizontal (p. ej. los últimos 30 días).
    """
    left, right, top, bottom = 12, 12, 14, 14
    prices = [price for _, points in series for _, price in points]
    low, high = min(prices), max(prices)
    span = (high - low) or 1.0
    days = max(last_day - first_day, 1)
    canvas = PngCanvas(width, height)
    canvas.border(BORDER)
    for price in (low, high):
        y = round(top + (1 - (price - low) / span) * (height - top - bottom))
        canvas.hline(y, left, width - right, GRID)
    for color, points in series:
        rgb = hex_to_rgb(color)
        coords = [(left + (day - first_day) / days * (width - left - right),
                   top + (1 - (price - low) / span) * (height - top - bottom)) for day, price in points]
        for (x0, y0), (x1, y1) in zip(coords, coords[1:]):
            canvas.line(x0, y0, x1, y1, rgb, 1.0)
        for x, y in coords:
            canvas.disc(x, y, 3.0, rgb)
    return canvas.to_png()
