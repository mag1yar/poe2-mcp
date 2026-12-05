"""poe.ninja unique prices and their MCP tool, on a replaced transport."""

import json
import sqlite3
import zlib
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
LEAGUES = [{"id": n, "name": n} for n in (LEAGUE, "Standard")]
ETAG = 'W/"abc"'


class Feed:
    """Mock poe.ninja: ``pages[type]``, else an empty overview. ``status`` overrides
    the overviews, ``league_status`` the league list."""

    def __init__(self, pages):
        self.pages = pages
        self.requests = []
        self.status = 200
        self.league_status = 200
        self.conditions = []  # If-None-Match of the overview requests

    def __call__(self, request):
        if request.url.path.endswith("/leagues"):
            self.requests.append("leagues")
            if self.league_status != 200:
                return httpx.Response(self.league_status)
            return httpx.Response(200, json=LEAGUES)
        self.requests.append(request.url.params["type"])
        self.conditions.append(request.headers.get("If-None-Match"))
        if self.status == 200 and self.conditions[-1] == ETAG:
            return httpx.Response(304)
        if self.status != 200:
            return httpx.Response(self.status, headers={"Retry-After": "120"})
        return httpx.Response(
            200,
            json=self.pages.get(request.url.params["type"], EMPTY),
            headers={"ETag": ETAG},
        )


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
    assert feed.requests == ["leagues", "UniqueWeapons"]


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
    assert other.requests == ["leagues", "UniqueWeapons"]
    assert other.conditions == [ETAG]


async def test_not_modified_keeps_one_snapshot_and_restarts_the_hour(tmp_path):
    prices, _ = make(tmp_path)
    await prices.report("Redbeak", LEAGUE)
    later, _ = make(tmp_path, now=NOW + 3600)
    assert "2026-12-05 13:45 UTC" in await later.report("Redbeak", LEAGUE)
    assert await later.snapshot_count(LEAGUE, "UniqueWeapons") == 1
    soon, feed = make(tmp_path, now=NOW + 3700)
    await soon.report("Redbeak", LEAGUE)
    assert feed.requests == []


async def test_other_categories_are_asked_until_found(tmp_path):
    hat = {**FIXTURE["lines"][0], "name": "Test Hat"}
    prices, feed = make(
        tmp_path,
        {"UniqueWeapons": FIXTURE, "UniqueArmours": {"core": FIXTURE["core"], "lines": [hat]}},
    )
    assert "Test Hat" in await prices.report("Test Hat", LEAGUE)
    assert feed.requests == ["leagues", "UniqueWeapons", "UniqueArmours"]


async def test_missing_item_lists_what_was_searched_and_is_cached(tmp_path):
    prices, feed = make(tmp_path)
    text = await prices.report("Nothing Here", LEAGUE)
    assert "No unique" in text and "UniqueArmours" in text
    first = len(feed.requests)
    assert first == 1 + len(ninja_prices.CATEGORIES)
    await prices.report("Nothing Here", LEAGUE)
    assert len(feed.requests) == first


async def test_league_without_weapons_is_not_asked_further(tmp_path):
    prices, feed = make(tmp_path, {})
    assert "no data" in await prices.report("Redbeak", LEAGUE)
    assert feed.requests == ["leagues", "UniqueWeapons"]


async def test_unknown_league_costs_only_the_league_list(tmp_path):
    prices, feed = make(tmp_path)
    text = await prices.report("Redbeak", "Nope")
    assert "Unknown league" in text and LEAGUE in text
    await prices.report("Redbeak", "Nope2")
    assert feed.requests == ["leagues"]


@pytest.mark.parametrize("status", [403, 404, 400])
async def test_an_error_stops_after_one_request(tmp_path, status):
    prices, _ = make(tmp_path)
    await prices.report("Redbeak", LEAGUE, category="UniqueCharms")  # caches the leagues
    later, feed = make(tmp_path)
    feed.status = status
    text = await later.report("Redbeak", LEAGUE)
    assert feed.requests == ["UniqueWeapons"]
    assert f"HTTP {status}" in text and "not asked" in text

    cold, feed = make(tmp_path / "b")
    feed.league_status = status
    assert f"HTTP {status}" in await cold.report("Redbeak", LEAGUE)
    assert feed.requests == ["leagues"]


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
    assert feed.requests == ["leagues", "UniqueWeapons"]


async def test_failing_league_list_means_cached_prices_only(tmp_path):
    prices, _ = make(tmp_path)
    await prices.report("Redbeak", LEAGUE)
    later, feed = make(tmp_path, now=NOW + 7200)
    feed.league_status = 403
    text = await later.report("Redbeak", LEAGUE)
    assert "7,798.00" in text and "HTTP 403" in text
    assert feed.requests == ["leagues"]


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


# --- small review findings ---------------------------------------------------


def page(*names):
    return {"core": FIXTURE["core"], "lines": [{**FIXTURE["lines"][0], "name": n} for n in names]}


async def test_exact_name_in_a_later_category_beats_an_earlier_partial_one(tmp_path):
    pages = {"UniqueWeapons": page("Test Hat Cleaver"), "UniqueArmours": page("Test Hat")}
    prices, feed = make(tmp_path, pages)
    text = await prices.report("test hat", LEAGUE)
    assert "# Test Hat - " in text and "Cleaver" not in text
    assert feed.requests == ["leagues", "UniqueWeapons", "UniqueArmours"]

    # without an exact match anywhere the first partial one is the answer
    other, _ = make(tmp_path / "b", pages)
    assert "# Test Hat Cleaver - " in await other.report("hat clea", LEAGUE)


async def test_partial_match_survives_an_error_in_a_later_category(tmp_path):
    prices, _ = make(tmp_path)
    await prices.report("Redbeak", LEAGUE)
    later, feed = make(tmp_path, now=NOW + 60)
    feed.status = 403
    text = await later.report("redbea", LEAGUE)
    assert "7,798.00" in text and "HTTP 403" in text
    assert feed.requests == ["UniqueArmours"]


async def test_snapshots_unconfirmed_for_30_days_are_deleted(tmp_path):
    prices, _ = make(tmp_path)
    await prices.report("Redbeak", LEAGUE, category="UniqueWeapons")
    later, _ = make(tmp_path, now=NOW + ninja_prices.KEEP_SECONDS + 1)
    await later.report("Redbeak", LEAGUE, category="UniqueCharms")
    assert await later.snapshot_count(LEAGUE, "UniqueWeapons") == 0
    assert await later.snapshot_count(LEAGUE, "UniqueCharms") == 1


async def test_confirmed_old_snapshot_is_not_deleted(tmp_path):
    prices, _ = make(tmp_path)
    await prices.report("Redbeak", LEAGUE, category="UniqueWeapons")
    later, _ = make(tmp_path, now=NOW + ninja_prices.KEEP_SECONDS + 1)
    await later.report("Redbeak", LEAGUE, category="UniqueWeapons")  # 304
    await later.report("Redbeak", LEAGUE, category="UniqueCharms")
    assert await later.snapshot_count(LEAGUE, "UniqueWeapons") == 1


async def test_old_four_column_table_is_migrated(tmp_path):
    body = zlib.compress(json.dumps(ninja_prices._clean(FIXTURE)).encode())
    with sqlite3.connect(tmp_path / "ninja.db") as db:
        db.execute(
            "CREATE TABLE ninja_snapshot (league TEXT, category TEXT, ts REAL, body BLOB, "
            "PRIMARY KEY (league, category, ts))"
        )
        db.execute(
            "INSERT INTO ninja_snapshot VALUES (?, ?, ?, ?)",
            (LEAGUE.lower(), "UniqueWeapons", NOW - 7200, body),
        )

    # the old snapshot is still readable when the source fails
    prices, feed = make(tmp_path)
    feed.status = 403
    text = await prices.report("Redbeak", LEAGUE, category="UniqueWeapons")
    assert "7,798.00" in text and "2026-12-05 10:45 UTC" in text

    later, _ = make(tmp_path, now=NOW + 3600)
    assert "2026-12-05 13:45 UTC" in await later.report("Redbeak", LEAGUE, category="UniqueWeapons")
    assert await later.snapshot_count(LEAGUE, "UniqueWeapons") == 2


@pytest.mark.parametrize("league", ["Forbidden Rites", "forbidden-rites"])
async def test_league_matches_by_name_and_by_id(tmp_path, monkeypatch, league):
    monkeypatch.setitem(globals(), "LEAGUES", [{"id": "forbidden-rites", "name": LEAGUE}])
    prices, _ = make(tmp_path)
    assert "7,798.00" in await prices.report("Redbeak", league)
    unknown = await prices.report("Redbeak", "Nope")
    assert LEAGUE in unknown and "forbidden-rites" not in unknown
