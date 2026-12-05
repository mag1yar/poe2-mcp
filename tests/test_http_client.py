"""Shared HTTP layer: rate-limit headers, 429 handling, circuit breaker. No network."""

import httpx
import pytest

from src.api import http_client
from src.api.http_client import RateLimitedError, make_client, parse_rate_limit_wait


@pytest.fixture(autouse=True)
def _fresh_hosts():
    http_client._HOSTS.clear()
    yield
    http_client._HOSTS.clear()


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


async def test_circuit_breaker_after_repeated_403():
    client, seen = _client([httpx.Response(403), httpx.Response(403)])
    async with client:
        assert (await client.get("https://www.pathofexile.com/a")).status_code == 403
        assert (await client.get("https://www.pathofexile.com/b")).status_code == 403
        with pytest.raises(RateLimitedError, match="circuit open"):
            await client.get("https://www.pathofexile.com/c")
        assert len(seen) == 2
