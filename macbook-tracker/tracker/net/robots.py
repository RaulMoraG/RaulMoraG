"""Analizador de robots.txt con comodines (* y $). Regla más larga gana; en empate, Allow.

IMPORTANTE: robots.txt es solo un mínimo técnico, NO una autorización (ver NOTAS_CONDICIONES.md).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional

USER_AGENT = "MacBookPriceTracker/1.0 (uso personal, bajo volumen, no comercial)"
_LINE_RE = re.compile(r"(?i)\s*(user-agent|allow|disallow|crawl-delay)\s*:\s*(.*)$")


@dataclass
class RobotsGroup:
    """Un grupo de robots.txt: uno o varios User-agent consecutivos y sus reglas."""

    agents: list[str] = field(default_factory=list)
    rules: list[tuple[str, str]] = field(default_factory=list)  # ("allow"|"disallow", patrón)
    delay: Optional[str] = None


@dataclass(frozen=True)
class RobotsDecision:
    """Resultado de consultar una ruta: permitido, regla que decide y Crawl-delay aplicable."""

    allowed: bool
    rule: Optional[str]
    crawl_delay: Optional[float]


def parse_robots(text: str) -> list[RobotsGroup]:
    """Agrupa las líneas: los User-agent CONSECUTIVOS comparten grupo; una regla cierra la cabecera del grupo."""
    groups: list[RobotsGroup] = []
    current: Optional[RobotsGroup] = None
    last_was_agent = False
    for raw in text.splitlines():
        match = _LINE_RE.match(raw.split("#", 1)[0])
        if not match:
            continue
        key, value = match.group(1).lower(), match.group(2).strip()
        if key == "user-agent":
            if current is None or not last_was_agent:
                current = RobotsGroup()
                groups.append(current)
            current.agents.append(value.lower())
            last_was_agent = True
            continue
        last_was_agent = False
        if current is None:
            continue
        if key == "crawl-delay":
            current.delay = value
        else:
            current.rules.append((key, value))
    return groups


def _pattern_regex(pattern: str) -> "re.Pattern[str]":
    """Convierte un patrón de robots.txt (con * y $ final) en expresión regular anclada al inicio."""
    escaped = re.escape(pattern).replace(r"\*", ".*")
    if escaped.endswith(r"\$"):
        escaped = escaped[:-2] + "$"
    return re.compile(escaped)


def _applicable_groups(groups: list[RobotsGroup], token: str) -> list[RobotsGroup]:
    """Grupos que nombran a nuestro agente; si no hay ninguno, los del comodín *."""
    specific = [g for g in groups if any(a != "*" and a in token for a in g.agents)]
    return specific or [g for g in groups if "*" in g.agents]


def decide(groups: list[RobotsGroup], path: str, token: str = USER_AGENT) -> RobotsDecision:
    """¿Se puede pedir `path` (ruta + consulta)? La regla más larga gana; en empate, Allow."""
    selected = _applicable_groups(groups, token.lower())
    best_len, allowed, best_rule = -1, True, None
    for group in selected:
        for kind, pattern in group.rules:
            if not pattern or not _pattern_regex(pattern).match(path):
                continue
            if len(pattern) > best_len or (len(pattern) == best_len and kind == "allow"):
                best_len, allowed, best_rule = len(pattern), kind == "allow", pattern
    delay: Optional[float] = None
    for group in selected:
        if group.delay:
            try:
                delay = float(group.delay)
            except ValueError:
                delay = None
            break
    return RobotsDecision(allowed, best_rule, delay)
