"""Trade2: link always, auto search only with POESESSID, 1 search + 1 fetch, stop on 429."""

import json
import logging
from types import SimpleNamespace
from urllib.parse import parse_qs, unquote, urlparse

import httpx
import pytest

from src.api import http_client, trade_api
from src.api.http_client import USER_AGENT, RateLimitedError
from src.api.trade_api import TradeAPI, TradeError, build_search_query, build_search_url
from src.mcp_server import PoE2BuildOptimizerMCP

SECRET = "s3cr3t-poesessid-value-0123456789"
BROWSER_HEADERS = ("origin", "referer", "x-requested-with", "sec-fetch-mode", "sec-fetch-site")


@pytest.fixture(autouse=True)
def _no_env_cookie(monkeypatch):
    monkeypatch.setattr(trade_api.settings, "POESESSID", None)


class Recorder:
    def __init__(self, search_status=200, fetch_status=200, headers=None):
        self.requests = []
        self.search_status = search_status
        self.fetch_status = fetch_status
        self.headers = headers or {}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.method == "POST":
            body = {"id": "Q1", "total": 3, "result": ["a", "b", "c"]}
            return httpx.Response(self.search_status, json=body, headers=self.headers)
        listing = {
            "id": "a",
            "listing": {"price": {"amount": 5, "currency": "exalted"}, "account": {"name": "x"}},
            "item": {"typeLine": "Sapphire Ring", "explicitMods": ["+30% to Cold Resistance"]},
        }
        return httpx.Response(self.fetch_status, json={"result": [listing]})


def make_api(rec, poesessid=SECRET):
    return TradeAPI(poesessid=poesessid, transport=httpx.MockTransport(rec))


def test_link_is_built_without_network():
    query = build_search_query(
        {"type": "Sapphire Ring", "stats": [{"id": "explicit.stat_1", "min": 20}], "max_price": 10}
    )
    url = build_search_url("Rise of the Abyssal", query)
    parsed = urlparse(url)
    assert parsed.netloc == "www.pathofexile.com"
    assert unquote(parsed.path) == "/trade2/search/poe2/Rise of the Abyssal"
    q = json.loads(parse_qs(parsed.query)["q"][0])
    assert q == query
    assert q["query"]["type"] == "Sapphire Ring"
    assert q["query"]["stats"][0]["filters"] == [{"id": "explicit.stat_1", "value": {"min": 20}}]
    assert q["query"]["filters"]["trade_filters"]["filters"]["price"] == {
        "max": 10,
        "option": "exalted",
    }


async def test_no_cookie_no_request():
    rec = Recorder()
    api = make_api(rec, poesessid=None)
    assert not api.enabled
    assert await api.search("Standard", build_search_query({"type": "Ring"})) is None
    assert rec.requests == []
    await api.close()


async def test_cookie_one_search_one_fetch_honest_headers():
    rec = Recorder()
    api = make_api(rec)
    result = await api.search("Standard", build_search_query({"type": "Ring"}), limit=10)
    await api.close()

    assert [r.method for r in rec.requests] == ["POST", "GET"]
    assert rec.requests[1].url.path == "/api/trade2/fetch/a,b,c"
    assert rec.requests[1].url.params["query"] == "Q1"
    for r in rec.requests:
        assert r.headers["user-agent"] == USER_AGENT
        assert f"POESESSID={SECRET}" in r.headers["cookie"]
        assert not any(h in r.headers for h in BROWSER_HEADERS)
    assert result["total"] == 3
    assert result["items"][0]["price"]["amount"] == 5


async def test_429_stops_and_blocks_host():
    rec = Recorder(search_status=429, headers={"Retry-After": "600"})
    api = make_api(rec)
    with pytest.raises(RateLimitedError):
        await api.search("Standard", build_search_query({}))
    assert len(rec.requests) == 1  # no fetch, no retry
    with pytest.raises(RateLimitedError):  # next call fails fast, nothing sent
        await api.search("Standard", build_search_query({}))
    assert len(rec.requests) == 1
    await api.close()


def _server(api):
    fake = SimpleNamespace(trade_api=api)
    fake._format_trade_item = lambda i, item: PoE2BuildOptimizerMCP._format_trade_item(
        fake, i, item
    )
    return fake


async def _tool(api, **args):
    out = await PoE2BuildOptimizerMCP._handle_search_trade_items(
        _server(api), {"league": "Standard", "type": "Ring", **args}
    )
    return out[0].text


async def test_tool_without_cookie_returns_link_only():
    rec = Recorder()
    text = await _tool(make_api(rec, poesessid=None))
    assert "https://www.pathofexile.com/trade2/search/poe2/Standard?q=" in text
    assert "Automatic search is off" in text
    assert rec.requests == []


async def test_cookie_never_leaks(caplog):
    caplog.set_level(logging.DEBUG)
    texts = []
    for rec in (
        Recorder(),
        Recorder(search_status=403),
        Recorder(fetch_status=404),
        Recorder(search_status=429, headers={"Retry-After": "600"}),
    ):
        api = make_api(rec)
        texts.append(await _tool(api))
        assert SECRET not in repr(api)
        await api.close()
        http_client._HOSTS.clear()

    assert "Sapphire Ring" in texts[0]
    assert "HTTP 403" in texts[1]
    assert "Stopped" in texts[3]
    for text in texts:
        assert SECRET not in text
    assert SECRET not in caplog.text

    with pytest.raises(TradeError) as err:
        TradeAPI._json(httpx.Response(401), "search")
    assert SECRET not in str(err.value)
