"""Shared HTTP layer: rate-limit headers, 429 handling, circuit breaker. No network.

Host state is reset per test by the autouse fixture in conftest.py.
"""

import asyncio

import httpx
import pytest

from src.api import http_client
from src.api.http_client import RateLimitedError, make_client, parse_rate_limit_wait


def _client(responses):
    """Client whose transport answers with ``responses`` in order and logs requests."""
    seen = []

    def handler(request):
        seen.append(request)
        return responses[len(seen) - 1]

    return make_client(transport=httpx.MockTransport(handler)), seen


def test_parse_rate_limit_headers():
    rules = {"X-Rate-Limit-Rules": "Ip,Account", "X-Rate-Limit-Ip": "8:10:60,15:60:120"}
    calm = httpx.Headers({**rules, "X-Rate-Limit-Ip-State": "1:10:0,3:60:0"})
    assert parse_rate_limit_wait(calm) == 0
    # one hit away from the 60s window limit -> pause for that window
    near = httpx.Headers({**rules, "X-Rate-Limit-Ip-State": "1:10:0,14:60:0"})
    assert parse_rate_limit_wait(near) == 60
    restricted = httpx.Headers(
        {
            **rules,
            "X-Rate-Limit-Ip-State": "1:10:0,3:60:0",
            "X-Rate-Limit-Account": "5:5:30",
            "X-Rate-Limit-Account-State": "5:5:25",
        }
    )
    assert parse_rate_limit_wait(restricted) == 25
    assert parse_rate_limit_wait(httpx.Headers({"X-Rate-Limit-Rules": "Ip"})) == 0
    assert parse_rate_limit_wait(httpx.Headers({})) == 0


async def test_429_raises_and_pauses_host():
    client, seen = _client([httpx.Response(429, headers={"Retry-After": "120"})])
    async with client:
        with pytest.raises(RateLimitedError, match="HTTP 429"):
            await client.get("https://poe.ninja/poe2/api/x")
        # host is paused: the next call fails locally, nothing is sent
        with pytest.raises(RateLimitedError):
            await client.get("https://poe.ninja/poe2/api/y")
        assert len(seen) == 1
        assert seen[0].headers["User-Agent"] == http_client.USER_AGENT
        # other hosts are unaffected
        assert "www.pathofexile.com" not in http_client._HOSTS


async def test_queued_requests_recheck_block_after_sleep(monkeypatch):
    monkeypatch.setattr(http_client, "DEFAULT_LIMIT", (60, 3))  # 4th waits 1s, 5th 2s
    seen = []

    async def handler(request):
        seen.append(request)
        first = len(seen) == 1
        await asyncio.sleep(0.3)
        if first:
            return httpx.Response(429, headers={"Retry-After": "120"})
        return httpx.Response(200)

    async with make_client(transport=httpx.MockTransport(handler)) as client:
        results = await asyncio.gather(
            *(client.get(f"https://example.test/{i}") for i in range(5)),
            return_exceptions=True,
        )
    assert len(seen) == 3  # only the burst already in flight reached the server
    assert sum(isinstance(r, RateLimitedError) for r in results) == 3


async def test_circuit_breaker_after_repeated_403():
    client, seen = _client([httpx.Response(403), httpx.Response(403)])
    async with client:
        assert (await client.get("https://www.pathofexile.com/a")).status_code == 403
        assert (await client.get("https://www.pathofexile.com/b")).status_code == 403
        with pytest.raises(RateLimitedError, match="circuit open"):
            await client.get("https://www.pathofexile.com/c")
        assert len(seen) == 2


async def test_cloudflare_challenge_does_not_trip_breaker():
    challenge = {"Cf-Mitigated": "challenge"}
    client, seen = _client([httpx.Response(403, headers=challenge)] * 2 + [httpx.Response(200)])
    async with client:
        for _ in range(3):
            await client.get("https://poe.ninja/poe2/profile/a/character/b")
    assert len(seen) == 3


async def test_503_after_retries_trips_breaker(monkeypatch):
    monkeypatch.setattr(http_client, "RETRY_BASE", 0)
    monkeypatch.setattr(http_client, "DEFAULT_LIMIT", (600, 10))
    client, seen = _client([httpx.Response(503)] * 6)
    async with client:
        for _ in range(2):  # each call: 1 try + 2 retries
            assert (await client.get("https://example.test/x")).status_code == 503
        with pytest.raises(RateLimitedError, match="circuit open"):
            await client.get("https://example.test/x")
    assert len(seen) == 6


async def test_post_not_retried_on_5xx():
    client, seen = _client([httpx.Response(502)])
    async with client:
        assert (await client.post("https://www.pathofexile.com/api/s", json={})).status_code == 502
    assert len(seen) == 1
