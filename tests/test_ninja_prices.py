"""poe.ninja unique prices and their MCP tool, on a replaced transport."""

import json
from pathlib import Path

import httpx
import pytest

from src.api import currency_exchange as cx
from src.api import http_client, ninja_prices

FIXTURE = json.loads(
    (Path(__file__).parent / "fixtures" / "ninja_unique_weapons.json").read_text("utf-8")
)
NOW = 1_796_474_700  # 2026-12-05 12:45 UTC
LEAGUE = "Forbidden Rites"
EMPTY = {"core": FIXTURE["core"], "lines": []}


class Feed:
    """Mock poe.ninja: ``pages[type]``, else an empty overview. ``status`` overrides."""

    def __init__(self, pages):
        self.pages = pages
        self.requests = []
        self.status = 200

    def __call__(self, request):
        self.requests.append(request.url.params["type"])
        if self.status != 200:
            return httpx.Response(self.status, headers={"Retry-After": "120"})
        return httpx.Response(200, json=self.pages.get(request.url.params["type"], EMPTY))


@pytest.fixture(autouse=True)
def _fast_limits(monkeypatch):
    monkeypatch.setitem(http_client.HOST_LIMITS, "poe.ninja", (60000, 1000))


def make(tmp_path, pages=None, now=NOW):
    feed = Feed({"UniqueWeapons": FIXTURE} if pages is None else pages)
    prices = ninja_prices.NinjaPrices(
        db_path=tmp_path / "ninja.db", transport=httpx.MockTransport(feed), clock=lambda: now
    )
    return prices, feed


async def test_report_has_price_listings_time_source_and_lag(tmp_path):
    prices, feed = make(tmp_path)
    text = await prices.report("redbeak", LEAGUE)
    assert "Redbeak (Shortsword)" in text
    assert "7,798.00 Divine" in text and "3,020,165.40 Exalted" in text
    assert "3 listings" in text and "few listings" in text
    assert "2026-12-05 12:45 UTC" in text
    assert "poe.ninja" in text and "delayed" in text
    assert feed.requests == ["UniqueWeapons"]


async def test_all_bases_of_one_unique_are_shown_most_listed_first(tmp_path):
    prices, _ = make(tmp_path)
    text = await prices.report("Hrimnor's Hymn", LEAGUE)
    assert text.index("(Oak Greathammer)") < text.index("(Runemastered Oak Greathammer)")
    assert text.count("Hrimnor's Hymn (") == 3


async def test_one_request_per_hour_per_league_and_history_is_kept(tmp_path):
    prices, feed = make(tmp_path)
    await prices.report("Redbeak", LEAGUE)
    again, other = make(tmp_path, now=NOW + 3599)
    assert "Redbeak" in await again.report("Redbeak", LEAGUE.lower())
    assert other.requests == []

    later, other = make(tmp_path, now=NOW + 3600)
    await later.report("Redbeak", LEAGUE)
    assert other.requests == ["UniqueWeapons"]
    assert await later.snapshot_count(LEAGUE, "UniqueWeapons") == 2


async def test_other_categories_are_asked_until_found(tmp_path):
    hat = {**FIXTURE["lines"][0], "name": "Test Hat"}
    prices, feed = make(
        tmp_path,
        {"UniqueWeapons": FIXTURE, "UniqueArmours": {"core": FIXTURE["core"], "lines": [hat]}},
    )
    assert "Test Hat" in await prices.report("Test Hat", LEAGUE)
    assert feed.requests == ["UniqueWeapons", "UniqueArmours"]


async def test_missing_item_lists_what_was_searched_and_is_cached(tmp_path):
    prices, feed = make(tmp_path)
    text = await prices.report("Nothing Here", LEAGUE)
    assert "No unique" in text and "UniqueArmours" in text
    first = len(feed.requests)
    assert first == len(ninja_prices.CATEGORIES)
    await prices.report("Nothing Here", LEAGUE)
    assert len(feed.requests) == first


async def test_league_without_weapons_is_not_asked_further(tmp_path):
    prices, feed = make(tmp_path, {})
    assert "no data" in await prices.report("Redbeak", "Nope")
    assert feed.requests == ["UniqueWeapons"]


async def test_ambiguous_and_empty_names(tmp_path):
    prices, feed = make(tmp_path)
    text = await prices.report("r", LEAGUE)
    assert "name one" in text and "Redbeak" in text
    feed.requests.clear()
    assert "name" in await prices.report("  ", LEAGUE)
    assert "Unknown category" in await prices.report("Redbeak", LEAGUE, category="Maps")
    assert feed.requests == []


async def test_rate_limit_falls_back_to_the_old_snapshot(tmp_path):
    prices, _ = make(tmp_path)
    await prices.report("Redbeak", LEAGUE)
    later, feed = make(tmp_path, now=NOW + 7200)
    feed.status = 429
    text = await later.report("Redbeak", LEAGUE)
    assert "7,798.00" in text and "2026-12-05 12:45 UTC" in text and "paused" in text


async def test_http_error_is_reported_and_not_repeated_within_the_hour(tmp_path):
    prices, feed = make(tmp_path)
    feed.status = 404
    assert "404" in await prices.report("Redbeak", LEAGUE, category="UniqueWeapons")
    await prices.report("Redbeak", LEAGUE, category="UniqueWeapons")
    assert feed.requests == ["UniqueWeapons"]


async def test_malformed_lines_are_dropped_and_format_change_is_not_stored(tmp_path):
    bad = {"core": FIXTURE["core"], "lines": ["x", {"name": "NoPrice"}] + FIXTURE["lines"]}
    prices, _ = make(tmp_path, {"UniqueWeapons": bad})
    assert "Redbeak" in await prices.report("Redbeak", LEAGUE)

    other, _ = make(tmp_path / "b", {"UniqueWeapons": {"new": "format"}})
    assert "unexpected response" in await other.report("Redbeak", LEAGUE)
    assert await other.snapshot_count(LEAGUE, "UniqueWeapons") == 0


async def test_tool_is_listed_and_takes_the_league_from_the_exchange(tmp_path, monkeypatch):
    from mcp import types

    from src.mcp_server import PoE2BuildOptimizerMCP

    prices, _ = make(tmp_path)

    async def league():
        return LEAGUE

    exchange = cx.CurrencyExchange(db_path=tmp_path / "cx.db")
    monkeypatch.setattr(exchange, "current_league", league)
    monkeypatch.setattr(cx, "default_exchange", lambda: exchange)
    monkeypatch.setattr(ninja_prices, "default_prices", lambda: prices)

    server = PoE2BuildOptimizerMCP()
    handler = server.server.request_handlers[types.ListToolsRequest]
    listed = await handler(types.ListToolsRequest(method="tools/list"))
    assert "unique_price" in {t.name for t in listed.root.tools}
    answer = await server.handle_call_tool("unique_price", {"item": "Redbeak"})
    assert LEAGUE in answer[0].text and "poe.ninja" in answer[0].text
