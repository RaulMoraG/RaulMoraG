"""Utilidades de fecha y hora: UTC y hora local de Bélgica (Europe/Brussels)."""
from __future__ import annotations

import datetime as dt

BRUSSELS_TZ_NAME = "Europe/Brussels"
ISO_UTC = "%Y-%m-%dT%H:%M:%SZ"


def utc_now() -> dt.datetime:
    """Devuelve la hora actual en UTC (con zona horaria)."""
    return dt.datetime.now(dt.timezone.utc)


def format_utc(moment: dt.datetime) -> str:
    """Formatea un instante como ISO 8601 UTC con sufijo Z."""
    return moment.astimezone(dt.timezone.utc).strftime(ISO_UTC)


def parse_utc(text: str) -> dt.datetime:
    """Interpreta una cadena ISO UTC (con o sin Z) y devuelve un datetime con zona UTC."""
    clean = text.strip().replace("Z", "+00:00")
    moment = dt.datetime.fromisoformat(clean)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=dt.timezone.utc)
    return moment.astimezone(dt.timezone.utc)


def _last_sunday(year: int, month: int) -> dt.date:
    """Último domingo del mes dado."""
    day = dt.date(year + (month == 12), month % 12 + 1, 1) - dt.timedelta(days=1)
    return day - dt.timedelta(days=(day.weekday() + 1) % 7)


def _eu_summer_time(moment_utc: dt.datetime) -> bool:
    """Regla UE del horario de verano: del último domingo de marzo al último de octubre, 01:00 UTC."""
    year = moment_utc.year
    start = dt.datetime.combine(_last_sunday(year, 3), dt.time(1), dt.timezone.utc)
    end = dt.datetime.combine(_last_sunday(year, 10), dt.time(1), dt.timezone.utc)
    return start <= moment_utc < end


def to_brussels(moment: dt.datetime) -> dt.datetime:
    """Convierte un instante a la hora de Bélgica. Usa zoneinfo si hay tzdata y, si no, la regla UE."""
    moment = moment.astimezone(dt.timezone.utc)
    try:
        from zoneinfo import ZoneInfo

        return moment.astimezone(ZoneInfo(BRUSSELS_TZ_NAME))
    except Exception:  # sin base de datos de zonas horarias (entornos mínimos)
        offset = 2 if _eu_summer_time(moment) else 1
        return moment.astimezone(dt.timezone(dt.timedelta(hours=offset)))


def format_local(moment: dt.datetime) -> str:
    """Hora de Bélgica en formato ISO con desfase (por ejemplo 2026-12-30T08:00:00+01:00)."""
    return to_brussels(moment).replace(microsecond=0).isoformat()


def local_date(utc_text: str) -> str:
    """Fecha (AAAA-MM-DD) en Bélgica de un instante UTC en texto ISO."""
    return to_brussels(parse_utc(utc_text)).date().isoformat()
