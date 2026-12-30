"""Cliente HTTP respetuoso: User-Agent honesto, robots.txt, pausas, circuito por sitio y registro.

Reglas (ver NOTAS_CONDICIONES.md): nunca se suplanta un navegador; ante un reto anti-bot,
mantenimiento o corte de red se registra y se CORTA ese sitio en la ejecución, sin reintentos.
"""
from __future__ import annotations

import logging
import re
import subprocess
import time
from dataclasses import dataclass
from typing import Callable, Optional
from urllib.parse import urlparse

from tracker.models import (RequestRecord, STATUS_BLOCKED, STATUS_ERROR, STATUS_MAINTENANCE, STATUS_OK,
                            STATUS_PENDING)
from tracker.net.robots import USER_AGENT, RobotsGroup, decide, parse_robots
from tracker.timeutil import format_utc, utc_now

LOG = logging.getLogger("tracker.http")
DEFAULT_DELAY_S = 1.5
DEFAULT_BUDGET_S = 480.0
ACCEPT_LANGUAGE = "fr-BE,fr;q=0.9"

# (código HTTP, cuerpo, error de transporte). 0 + error = fallo de red/TLS/proxy.
RawFetch = tuple[int, str, str]
Fetcher = Callable[[str, int], RawFetch]

_MAINTENANCE_RE = re.compile(r"temporairement indisponible|even niet bereikbaar|maintenance")
_CHALLENGE_RE = re.compile(r"captcha-delivery|enable js and disable|not a robot|validatecaptcha|awswaf|access denied|establishing a secure connection")


def curl_fetch(url: str, timeout_s: int = 30) -> RawFetch:
    """Una sola petición con curl (TLS verificado, redirecciones, UA honesto). Sin cabeceras falsas."""
    command = ["curl", "-sL", "-m", str(timeout_s), "-A", USER_AGENT, "-H", "Accept-Language: " + ACCEPT_LANGUAGE,
               "-w", "\n%{http_code}", url]
    try:
        result = subprocess.run(command, capture_output=True, timeout=timeout_s + 10)
    except Exception as exc:  # curl ausente, tiempo agotado...
        return 0, "", "curl falló: %s" % exc
    output = result.stdout.decode("utf-8", "replace")
    body, _, code = output.rpartition("\n")
    if result.returncode != 0 or not code.strip().isdigit() or code == "000":
        return 0, "", "curl rc=%s (red/TLS/proxy)" % result.returncode
    return int(code), body, ""


def classify_response(code: int, body: str, error: str = "") -> Optional[tuple[str, str]]:
    """Detecta error de red, mantenimiento o reto anti-bot. -> (estado, motivo), o None si la página parece normal."""
    if error:
        return STATUS_ERROR, error
    low = body.lower()
    if _MAINTENANCE_RE.search(low) and (code >= 500 or len(body) < 12000):
        return STATUS_MAINTENANCE, ("HTTP %d con página de mantenimiento servida desde este entorno "
                                    "(puede verse distinto en otro equipo/red)" % code)
    if code in (202, 403, 429) or _CHALLENGE_RE.search(low):
        return STATUS_BLOCKED, "HTTP %d + reto anti-bot/WAF (no se intenta superar)" % code
    if code >= 400:
        return STATUS_ERROR, "HTTP %d" % code
    return None


@dataclass
class Response:
    """Resultado de una petición: el cuerpo solo es utilizable si outcome == ok y HTTP 200."""

    code: int
    body: str
    error: str
    outcome: str

    @property
    def ok(self) -> bool:
        """True si la página se leyó con normalidad (HTTP 200 sin reto)."""
        return self.outcome == STATUS_OK and self.code == 200


class HttpClient:
    """Cliente con robots.txt, pausa mínima por sitio, presupuesto de tiempo, circuito y registro."""

    def __init__(self, fetcher: Fetcher = curl_fetch, delay_s: float = DEFAULT_DELAY_S,
                 budget_s: float = DEFAULT_BUDGET_S, clock: Callable[[], float] = time.time,
                 sleeper: Callable[[float], None] = time.sleep) -> None:
        self.fetcher, self.base_delay, self.budget_s = fetcher, delay_s, budget_s
        self.clock, self.sleeper = clock, sleeper
        self.started = clock()
        self.log: list[RequestRecord] = []
        self._last_request: dict[str, float] = {}
        self._robots: dict[str, Optional[list[RobotsGroup]]] = {}
        self._delay: dict[str, float] = {}
        self._dead: dict[str, tuple[str, str]] = {}
        self._cache: dict[str, Response] = {}

    # ------------------------------------------------------------------ utilidades internas
    def _record(self, store: str, url: str, code: int, outcome: str, reason: str, ms: int) -> None:
        """Añade una línea al registro de peticiones."""
        self.log.append(RequestRecord(format_utc(utc_now()), store, url, code, outcome, reason, ms))

    def _pause(self, host: str) -> None:
        """Espera hasta cumplir la pausa mínima entre peticiones al mismo sitio."""
        gap = self._delay.get(host, self.base_delay) - (self.clock() - self._last_request.get(host, 0.0))
        if gap > 0:
            self.sleeper(gap)
        self._last_request[host] = self.clock()

    def _skip(self, store: str, url: str, outcome: str, reason: str, status: str = STATUS_PENDING) -> Response:
        """Registra una petición NO realizada (robots, circuito, presupuesto) y devuelve un Response sin cuerpo."""
        self._record(store, url, 0, outcome, reason, 0)
        return Response(0, "", reason, status)

    def _timed_fetch(self, url: str, timeout_s: int) -> tuple[RawFetch, int]:
        """Hace la petición y devuelve (resultado, milisegundos)."""
        started = self.clock()
        raw = self.fetcher(url, timeout_s)
        return raw, int((self.clock() - started) * 1000)

    # ------------------------------------------------------------------ robots.txt
    def _load_robots(self, store: str, host: str) -> None:
        """Descarga y analiza robots.txt de un sitio (una vez por ejecución)."""
        url = "https://%s/robots.txt" % host
        self._pause(host)
        (code, body, error), ms = self._timed_fetch(url, 20)
        readable = code == 200 and re.search(r"(?im)^\s*user-agent\s*:", body)
        if readable:
            self._robots[host] = parse_robots(body)
            self._record(store, url, code, STATUS_OK, "", ms)
        elif code in (404, 410):
            self._robots[host] = []
            self._record(store, url, code, STATUS_OK, "sin robots.txt: sin reglas publicadas", ms)
        else:
            self._robots[host] = None
            outcome, reason = classify_response(code, body, error) or (STATUS_ERROR, "HTTP %s" % code)
            self._record(store, url, code, outcome, reason, ms)

    def robots_allows(self, store: str, host: str, path: str) -> tuple[bool, str]:
        """(permitido, motivo). Si robots.txt no se puede leer NO se pide nada hasta poder comprobarlo."""
        if host not in self._robots:
            self._load_robots(store, host)
        groups = self._robots[host]
        if groups is None:
            return False, "robots.txt no legible: no se pide hasta poder comprobar las normas del sitio"
        decision = decide(groups, path)
        if decision.crawl_delay:
            self._delay[host] = max(self.base_delay, decision.crawl_delay)
        if decision.allowed:
            return True, ""
        return False, "robots.txt prohíbe esta ruta (regla %s)" % decision.rule

    # ------------------------------------------------------------------ petición pública
    def over_budget(self) -> bool:
        """True si se agotó el presupuesto total de tiempo de la ejecución."""
        return self.clock() - self.started > self.budget_s

    def get(self, store: str, url: str, timeout_s: int = 30) -> Response:
        """Pide una URL respetando circuito, presupuesto, robots.txt y pausa. Las lecturas repetidas usan caché."""
        if url in self._cache:
            return self._cache[url]
        response = self._get_uncached(store, url, timeout_s)
        if response.outcome in (STATUS_OK, STATUS_ERROR, STATUS_BLOCKED, STATUS_MAINTENANCE):
            self._cache[url] = response
        return response

    def _get_uncached(self, store: str, url: str, timeout_s: int) -> Response:
        """Una petición real (si las reglas lo permiten)."""
        parts = urlparse(url)
        host = parts.hostname or ""
        path = parts.path + ("?" + parts.query if parts.query else "")
        if host in self._dead:
            cause, reason = self._dead[host]
            return self._skip(store, url, "circuit_open", "sitio cortado en esta ejecución: " + reason, cause)
        if self.over_budget():
            return self._skip(store, url, "skipped_budget", "presupuesto de tiempo agotado")
        allowed, why = self.robots_allows(store, host, path)
        if not allowed:
            return self._skip(store, url, "robots", why)
        self._pause(host)
        (code, body, error), ms = self._timed_fetch(url, timeout_s)
        verdict = classify_response(code, body, error)
        if verdict is None:
            self._record(store, url, code, STATUS_OK, "", ms)
            return Response(code, body, "", STATUS_OK)
        outcome, reason = verdict
        if outcome in (STATUS_BLOCKED, STATUS_MAINTENANCE) or (outcome == STATUS_ERROR and code == 0):
            self._dead[host] = (outcome, reason)
            LOG.warning("sitio cortado (%s) %s: %s", outcome, host, reason)
        self._record(store, url, code, outcome, reason, ms)
        return Response(code, body, reason, outcome)

    def request_count(self) -> int:
        """Número de líneas del registro (peticiones reales y omitidas)."""
        return len(self.log)
