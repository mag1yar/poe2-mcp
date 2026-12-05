"""
Single HTTP layer for every outbound request.

- Honest User-Agent (no browser impersonation).
- Per-host token bucket; nothing is locked while sleeping (the bookkeeping has
  no ``await``, so asyncio cannot interleave it).
- Reads ``X-Rate-Limit-Rules`` / ``X-Rate-Limit-<rule>`` / ``-State`` and pauses
  the host when it is close to a limit.
- 429: the host is paused for ``Retry-After`` and ``RateLimitedError`` is raised.
  Callers must not fall back to other sources on it.
- Retries 5xx and network errors of GET/HEAD (POST: connect errors only),
  ``RETRIES`` times with 1s, 2s pauses; a request can set
  ``extensions={"retries": n}`` to override.
- Circuit breaker: ``STRIKES`` consecutive 429/403 (not Cloudflare challenges)
  or 503-after-retries from a host pause it for ``CIRCUIT_SECONDS``.

Use ``make_client(...)`` instead of ``httpx.AsyncClient(...)``.
"""

import asyncio
import logging
import re
import time
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Dict, Optional, Tuple

import httpx

logger = logging.getLogger(__name__)


def _project_version() -> str:
    try:
        return version("poe2-mcp")
    except PackageNotFoundError:
        pyproject = Path(__file__).resolve().parents[2] / "pyproject.toml"
        match = pyproject.exists() and re.search(
            r'^version\s*=\s*"([^"]+)"', pyproject.read_text(encoding="utf-8"), re.M
        )
        return match.group(1) if match else "unknown"


USER_AGENT = f"poe2-mcp/{_project_version()} (+https://github.com/mag1yar/poe2-mcp)"

# host -> (requests per minute, burst). Server headers tighten these further.
HOST_LIMITS: Dict[str, Tuple[float, int]] = {
    "poe.ninja": (10, 3),
    "www.pathofexile.com": (6, 2),
    "web.poecdn.com": (6, 2),
}
DEFAULT_LIMIT: Tuple[float, int] = (10, 3)

MAX_WAIT = 60.0  # longer pauses fail fast instead of hanging a tool call
RETRIES = 2
RETRY_BASE = 1.0  # seconds; pauses are 1s, 2s
STRIKES = 2
CIRCUIT_SECONDS = 15 * 60


class RateLimitedError(Exception):
    """The host asked us to back off (429, circuit open, or a long rate-limit pause)."""

    def __init__(self, host: str, wait: float, reason: str):
        self.host = host
        self.wait = wait
        super().__init__(
            f"{host}: requests paused ({reason}); retry in ~{int(wait) + 1}s. "
            "Other sources were not tried, to avoid a ban."
        )


class _Host:
    def __init__(self, host: str):
        rpm, self.burst = HOST_LIMITS.get(host, DEFAULT_LIMIT)
        self.rate = rpm / 60.0
        self.tokens = float(self.burst)
        self.updated = time.monotonic()
        self.blocked_until = 0.0
        self.reason = ""
        self.strikes = 0


_HOSTS: Dict[str, _Host] = {}


def _host_state(host: str) -> _Host:
    if host not in _HOSTS:
        _HOSTS[host] = _Host(host)
    return _HOSTS[host]


def parse_rate_limit_wait(headers: httpx.Headers) -> float:
    """Seconds to pause a host, from GGG-style X-Rate-Limit-* headers.

    Each rule lists ``hits:period:restriction`` limits; its ``-State`` header
    lists current ``hits:period:restricted_seconds`` in the same order. Pause
    for the restriction if one is active, or for the whole period when one
    more hit would reach the limit.
    """
    wait = 0.0
    rules = [r.strip() for r in headers.get("X-Rate-Limit-Rules", "").split(",") if r.strip()]
    for rule in rules:
        limits = headers.get(f"X-Rate-Limit-{rule}", "").split(",")
        states = headers.get(f"X-Rate-Limit-{rule}-State", "").split(",")
        for limit, state in zip(limits, states):
            try:
                max_hits, period, _ = (int(x) for x in limit.split(":"))
                hits, _, restricted = (int(x) for x in state.split(":"))
            except ValueError:
                continue
            if restricted > 0:
                wait = max(wait, float(restricted))
            elif hits >= max_hits - 1:
                wait = max(wait, float(period))
    return wait


def _block(state: _Host, seconds: float, reason: str) -> None:
    until = time.monotonic() + seconds
    if until > state.blocked_until:
        state.blocked_until = until
        state.reason = reason


async def _acquire(host: str) -> None:
    state = _host_state(host)
    now = time.monotonic()
    state.tokens = min(state.burst, state.tokens + (now - state.updated) * state.rate)
    state.updated = now
    wait = max((1.0 - state.tokens) / state.rate, 0.0)
    if max(wait, state.blocked_until - now) > MAX_WAIT:
        raise RateLimitedError(
            host, max(wait, state.blocked_until - now), state.reason or "local rate limit"
        )
    state.tokens -= 1.0  # reserve the slot before sleeping
    if wait > 0:
        logger.debug(f"{host}: waiting {wait:.1f}s for rate limit")
        await asyncio.sleep(wait)
    # the host may have been paused (429, breaker) while we slept: re-check
    while (blocked := state.blocked_until - time.monotonic()) > 0:
        if blocked > MAX_WAIT:
            raise RateLimitedError(host, blocked, state.reason)
        await asyncio.sleep(blocked)


class SafeTransport(httpx.AsyncBaseTransport):
    """Wraps a real transport with the per-host policy described above."""

    def __init__(self, inner: Optional[httpx.AsyncBaseTransport] = None):
        self._inner = inner or httpx.AsyncHTTPTransport()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        host = request.url.host
        state = _host_state(host)
        # POST (trade search) is only retried when it never reached the server
        idempotent = request.method in ("GET", "HEAD")
        # per-request override: extensions={"retries": 0} (trade2 is one-shot)
        retries = request.extensions.get("retries", RETRIES)
        for attempt in range(retries + 1):
            last = attempt == retries
            await _acquire(host)
            try:
                response = await self._inner.handle_async_request(request)
            except httpx.TransportError as e:
                if last or not (idempotent or isinstance(e, httpx.ConnectError)):
                    raise
                logger.warning(f"{host}: {type(e).__name__}, retry {attempt + 1}/{retries}")
                await asyncio.sleep(RETRY_BASE * 2**attempt)
                continue

            header_wait = parse_rate_limit_wait(response.headers)
            if header_wait:
                _block(state, header_wait, "local pause: X-Rate-Limit near its limit")

            status = response.status_code
            retry = status >= 500 and idempotent and not last
            # Cloudflare bot challenges on HTML pages are not a verdict on the
            # JSON APIs of the same host; they stay out of the breaker.
            challenge = status == 403 and response.headers.get("Cf-Mitigated") == "challenge"
            if status == 429 or (status == 403 and not challenge) or (status == 503 and not retry):
                state.strikes += 1
                if state.strikes >= STRIKES:
                    _block(state, CIRCUIT_SECONDS, f"circuit open after repeated HTTP {status}")
                    logger.error(f"{host}: circuit open for {CIRCUIT_SECONDS // 60} min")
            elif status < 400:
                state.strikes = 0

            if status == 429:
                try:
                    retry_after = float(response.headers.get("Retry-After", "60"))
                except ValueError:
                    retry_after = 60.0
                _block(state, retry_after, "HTTP 429")
                await response.aclose()
                wait = state.blocked_until - time.monotonic()
                raise RateLimitedError(host, max(wait, 0.0), state.reason)

            if retry:
                await response.aclose()
                logger.warning(f"{host}: HTTP {status}, retry {attempt + 1}/{retries}")
                await asyncio.sleep(RETRY_BASE * 2**attempt)
                continue
            return response
        raise AssertionError("unreachable")

    async def aclose(self) -> None:
        await self._inner.aclose()


def make_client(
    *,
    headers: Optional[Dict[str, str]] = None,
    transport: Optional[httpx.AsyncBaseTransport] = None,
    **kwargs,
) -> httpx.AsyncClient:
    """``httpx.AsyncClient`` with the honest User-Agent and the safe transport."""
    return httpx.AsyncClient(
        headers={**(headers or {}), "User-Agent": USER_AGENT},
        transport=SafeTransport(transport),
        **kwargs,
    )
