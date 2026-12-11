"""Currency Exchange client and its two MCP tools, on a replaced transport."""

import copy
import json
import sqlite3
import zlib
from pathlib import Path

import httpx
import pytest

from src.api import currency_exchange as cx
from src.api import http_client

FIXTURE = json.loads(
    (Path(__file__).parent / "fixtures" / "currency_exchange_hour.json").read_text("utf-8")
)
HOUR = FIXTURE["next_change_id"] - 3600  # the hour the fixture was fetched for
NOW = HOUR + 3600 + 120  # two minutes after that hour closed
LEAGUE = "Forbidden Rites"
DIVINE = "Metadata/Items/Currency/CurrencyModValues"
EXALTED = "Metadata/Items/Currency/CurrencyAddModToRare"
OMEN = "Omen of Whittling"  # fixture: 278 traded for 5745 Divine


class Feed:
    """Mock CDN: serves ``hours[h]``; any other hour is 'not published yet'."""

    def __init__(self, hours):
        self.hours = hours
        self.requests = []

    def __call__(self, request):
        hour = int(request.url.path.rsplit("/", 1)[1])
        self.requests.append(hour)
        if hour in self.hours:
            return httpx.Response(200, json=self.hours[hour])
        return httpx.Response(200, json={"next_change_id": hour, "markets": []})


def snapshot(hour, markets=None):
    return {
        "next_change_id": hour + 3600,
        "markets": FIXTURE["markets"] if markets is None else markets,
    }


def scaled(item_factor, quote_factor):
    """Fixture markets with the omen's Divine market volumes multiplied."""
    markets = copy.deepcopy(FIXTURE["markets"])
    for market in markets:
        if any(i.endswith("OmenOnChaosLowestLevelMod") for i in market["market_pair"]):
            for item in market["market_pair"]:
                factor = quote_factor if item == DIVINE else item_factor
                market["volume_traded"][item] *= factor
    return markets


@pytest.fixture(autouse=True)
def _fast_limits(monkeypatch):
    monkeypatch.setitem(http_client.HOST_LIMITS, "web.poecdn.com", (60000, 1000))


def make(tmp_path, hours, now=NOW):
    feed = Feed(hours)
    exchange = cx.CurrencyExchange(
        db_path=tmp_path / "cx.db", transport=httpx.MockTransport(feed), clock=lambda: now
    )
    return exchange, feed


# --- parsing -----------------------------------------------------------------


def test_rate_is_the_volume_weighted_average_of_the_hour():
    quote = cx.market_quote(FIXTURE["markets"], LEAGUE, find_id(OMEN), DIVINE)
    assert quote["rate"] == pytest.approx(5745 / 278)
    assert (quote["low"], quote["high"]) == (pytest.approx(20), pytest.approx(22))
    assert (quote["item_volume"], quote["quote_volume"]) == (278, 5745)


def test_market_without_trades_has_no_rate():
    item = find_id("Essence of the Abyss")
    quote = cx.market_quote(FIXTURE["markets"], LEAGUE, item, EXALTED)
    assert quote["rate"] is None and quote["item_volume"] == 0


def test_unknown_id_is_shown_as_is():
    unknown = "Metadata/Items/Currency/CurrencyRerollRemnant"
    assert cx.item_name(unknown) == unknown
    assert cx.item_name(DIVINE) == "Divine Orb"


def find_id(name):
    return next(i for m in FIXTURE["markets"] for i in m["market_pair"] if cx.item_name(i) == name)


# --- one request per hour ----------------------------------------------------


async def test_stored_hour_is_never_requested_again(tmp_path):
    exchange, feed = make(tmp_path, {HOUR: snapshot(HOUR), HOUR - 3600: snapshot(HOUR - 3600)})
    await exchange.load(hours=2)
    await exchange.load(hours=2)
    assert sorted(feed.requests) == [HOUR - 3600, HOUR]

    # also across processes: the table is on disk
    again, other_feed = make(tmp_path, {})
    snapshots, _ = await again.load(hours=2)
    assert other_feed.requests == []
    assert sorted(snapshots) == [HOUR - 3600, HOUR]


async def test_unpublished_hour_is_not_stored_and_not_hammered(tmp_path):
    exchange, feed = make(tmp_path, {HOUR - 3600: snapshot(HOUR - 3600)})
    snapshots, _ = await exchange.load(hours=2)
    await exchange.load(hours=2)
    assert list(snapshots) == [HOUR - 3600]
    assert sorted(feed.requests) == [HOUR - 3600, HOUR]

    # once it is published, a later call picks it up
    exchange.clock = lambda: NOW + cx.RECHECK_SECONDS + 1
    feed.hours[HOUR] = snapshot(HOUR)
    snapshots, _ = await exchange.load(hours=2)
    assert HOUR in snapshots


async def test_new_requests_per_call_are_capped_and_newest_first(tmp_path):
    hours = {HOUR - i * 3600: snapshot(HOUR - i * 3600) for i in range(24)}
    exchange, feed = make(tmp_path, hours)
    snapshots, note = await exchange.load(hours=24)
    assert feed.requests == [HOUR - i * 3600 for i in range(cx.MAX_NEW_PER_CALL)]
    assert "call again" in note
    snapshots, _ = await exchange.load(hours=24)
    assert len(snapshots) == 2 * cx.MAX_NEW_PER_CALL


async def test_rate_limit_keeps_what_was_loaded(tmp_path):
    def handler(request):
        if request.url.path.endswith(str(HOUR)):
            return httpx.Response(200, json=snapshot(HOUR))
        return httpx.Response(429, headers={"Retry-After": "120"})

    exchange = cx.CurrencyExchange(
        db_path=tmp_path / "cx.db", transport=httpx.MockTransport(handler), clock=lambda: NOW
    )
    snapshots, note = await exchange.load(hours=3)
    assert list(snapshots) == [HOUR]
    assert "paused" in note


async def test_old_hour_with_404_is_not_stored_and_rechecked_after_a_day(tmp_path):
    hour = HOUR - 30 * 3600
    requests = []

    def handler(request):
        requests.append(int(request.url.path.rsplit("/", 1)[1]))
        if requests[-1] == hour and requests.count(hour) == 1:
            return httpx.Response(404)  # a short CDN failure
        return httpx.Response(200, json=snapshot(requests[-1]))

    now = [NOW]
    exchange = cx.CurrencyExchange(
        db_path=tmp_path / "cx.db",
        transport=httpx.MockTransport(handler),
        clock=lambda: now[0],
    )
    for _ in range(4):  # 31 hours, MAX_NEW_PER_CALL at a time
        snapshots, _ = await exchange.load(hours=31)
    assert hour not in snapshots and requests.count(hour) == 1

    now[0] = NOW + cx.RECHECK_SECONDS + 1  # not as soon as a late hour
    await exchange.load(hours=31)
    assert requests.count(hour) == 1

    now[0] = NOW + cx.RECHECK_GONE_SECONDS + 1
    for _ in range(4):
        snapshots, _ = await exchange.load(hours=31 + 24)
    assert hour in snapshots


async def test_null_row_left_by_older_code_is_asked_again(tmp_path):
    exchange, _ = make(tmp_path, {})
    await exchange.load(hours=1)  # creates the table
    with sqlite3.connect(tmp_path / "cx.db") as db:
        db.execute("INSERT INTO cx_snapshot VALUES (?, NULL)", (HOUR,))
    again, _ = make(tmp_path, {HOUR: snapshot(HOUR)})
    assert HOUR in (await again.load(hours=1))[0]


# --- malformed response ------------------------------------------------------


def broken_markets():
    """The fixture with the first market lacking volume_traded, plus other bad shapes."""
    markets = copy.deepcopy(FIXTURE["markets"])
    del markets[0]["volume_traded"]
    good = FIXTURE["markets"][1]
    return markets + [
        "not a market",
        {**good, "market_pair": [DIVINE]},
        {**good, "league": None},
        {**good, "lowest_ratio": None},
        {**good, "volume_traded": {DIVINE: "many"}},
    ]


async def test_malformed_market_is_skipped_not_stored(tmp_path):
    hours = {h: snapshot(h, broken_markets()) for h in (HOUR, HOUR - 3600)}
    exchange, _ = make(tmp_path, hours)
    snapshots, _ = await exchange.load(hours=2)
    assert snapshots[HOUR] == FIXTURE["markets"][1:]
    assert "Rising" in await exchange.trend_report(hours=2)

    again, _ = make(tmp_path, {})
    assert (await again.load(hours=2))[0][HOUR] == FIXTURE["markets"][1:]


async def test_bad_market_already_on_disk_is_skipped_on_read(tmp_path):
    exchange, _ = make(tmp_path, {HOUR: snapshot(HOUR)})
    await exchange.load(hours=1)
    with sqlite3.connect(tmp_path / "cx.db") as db:
        body = zlib.compress(json.dumps(broken_markets()).encode())
        db.execute("UPDATE cx_snapshot SET body = ?", (body,))
    assert (await exchange.load(hours=1))[0][HOUR] == FIXTURE["markets"][1:]


async def test_hour_with_no_readable_market_is_not_stored(tmp_path):
    exchange, feed = make(tmp_path, {HOUR: snapshot(HOUR, [{"new": "format"}])})
    snapshots, note = await exchange.load(hours=1)
    assert snapshots == {} and "unexpected response format" in note
    feed.hours[HOUR] = snapshot(HOUR)
    assert HOUR in (await exchange.load(hours=1))[0]


# --- small review findings ---------------------------------------------------


async def test_odd_number_of_hours_is_compared_in_full(tmp_path):
    hours = {HOUR - i * 3600: snapshot(HOUR - i * 3600) for i in range(3)}
    exchange, _ = make(tmp_path, hours)
    assert "average of 2 h" in await exchange.trend_report(hours=3)


async def test_ambiguous_items_with_one_name_show_their_ids(tmp_path, monkeypatch):
    twins = {DIVINE: "Twin Orb", EXALTED: "Twin Orb"}
    monkeypatch.setattr(cx, "_names", lambda: twins)
    exchange, _ = make(tmp_path, {HOUR: snapshot(HOUR)})
    text = await exchange.price_report("Twin Orb")
    assert DIVINE in text and EXALTED in text


async def test_empty_newest_hour_is_passed_over(tmp_path):
    exchange, _ = make(tmp_path, {HOUR: snapshot(HOUR, []), HOUR - 3600: snapshot(HOUR - 3600)})
    assert cx.hour_label(HOUR - 3600) in await exchange.price_report("Divine Orb")
    assert LEAGUE in await exchange.trend_report(hours=2)


async def test_non_numeric_hours_get_a_hint(tmp_path):
    exchange, feed = make(tmp_path, {})
    assert "whole numbers" in await exchange.trend_report(hours="day")
    assert feed.requests == []


async def test_window_of_empty_hours_says_so(tmp_path):
    exchange, _ = make(tmp_path, {h: snapshot(h, []) for h in (HOUR, HOUR - 3600)})
    for league in (None, LEAGUE):
        text = await exchange.trend_report(hours=2, league=league)
        assert "no trades" in text and "Unknown league" not in text


@pytest.mark.parametrize("snapshots", [{}, {HOUR: FIXTURE["markets"]}])
def test_trend_rows_with_less_than_two_hours_is_empty(snapshots):
    assert cx.trend_rows(snapshots, LEAGUE, DIVINE) == {}


# --- reports -----------------------------------------------------------------


async def test_price_report_states_hour_volume_lag_and_source(tmp_path):
    exchange, feed = make(tmp_path, {HOUR: snapshot(HOUR)})
    text = await exchange.price_report("omen of whittling")
    assert "20.67 Divine Orb" in text
    assert "278" in text and "5,745" in text
    assert cx.hour_label(HOUR) in text
    assert LEAGUE in text
    assert "web.poecdn.com" in text and "1 hour" in text
    assert feed.requests == [HOUR]


async def test_price_report_falls_back_to_the_previous_hour(tmp_path):
    exchange, _ = make(tmp_path, {HOUR - 3600: snapshot(HOUR - 3600)})
    assert cx.hour_label(HOUR - 3600) in await exchange.price_report("Divine Orb")


async def test_price_report_other_league_and_ambiguous_or_missing_item(tmp_path):
    exchange, _ = make(tmp_path, {HOUR: snapshot(HOUR)})
    assert "375" in await exchange.price_report("Chaos Orb", league="standard")
    ambiguous = await exchange.price_report("omen")
    assert "Omen of Whittling" in ambiguous and "Omen of Light" in ambiguous
    assert "No market" in await exchange.price_report("Headhunter")
    assert "Unknown league" in await exchange.price_report("Chaos Orb", league="Nope")


async def test_price_report_with_nothing_available(tmp_path):
    exchange, _ = make(tmp_path, {})
    assert "No Currency Exchange data" in await exchange.price_report("Divine Orb")


def test_trend_compares_the_two_halves_of_the_window():
    snapshots = {
        HOUR - 3 * 3600: FIXTURE["markets"],
        HOUR - 2 * 3600: FIXTURE["markets"],
        HOUR - 3600: scaled(2, 4),
        HOUR: scaled(2, 4),
    }
    rows = cx.trend_rows(snapshots, LEAGUE, DIVINE)
    row = rows[find_id(OMEN)]
    assert row["volume_before"] == pytest.approx(5745)  # Divine per hour
    assert row["volume_after"] == pytest.approx(4 * 5745)
    assert row["rate_before"] == pytest.approx(5745 / 278)
    assert row["rate_change"] == pytest.approx(100.0)  # percent
    assert row["volume_change"] == pytest.approx(300.0)


async def test_trend_report_ranks_movers_by_volume(tmp_path):
    hours = {
        HOUR: snapshot(HOUR, scaled(3, 3)),
        HOUR - 3600: snapshot(HOUR - 3600),
    }
    exchange, _ = make(tmp_path, hours)
    text = await exchange.trend_report(hours=2, quote="divine")
    rising = text.split("Rising")[1].split("Falling")[0]
    assert OMEN in rising and "+200%" in rising
    assert OMEN not in text.split("Falling")[1]
    assert "2 of 2 hours" in text
    assert "web.poecdn.com" in text


async def test_trend_report_for_one_item_and_with_one_hour_only(tmp_path):
    exchange, _ = make(
        tmp_path, {HOUR: snapshot(HOUR, scaled(1, 2)), HOUR - 3600: snapshot(HOUR - 3600)}
    )
    text = await exchange.trend_report(item=OMEN, hours=2)
    assert "+100%" in text and "Rising" not in text

    lonely, _ = make(tmp_path / "b", {HOUR: snapshot(HOUR)})
    assert "at least 2 hours" in await lonely.trend_report(hours=2)


# --- MCP tools ---------------------------------------------------------------


async def test_both_tools_are_listed_and_answer_from_the_fixture(tmp_path, monkeypatch):
    from mcp import types

    from src.mcp_server import PoE2BuildOptimizerMCP

    exchange, _ = make(tmp_path, {HOUR: snapshot(HOUR), HOUR - 3600: snapshot(HOUR - 3600)})
    monkeypatch.setattr(cx, "default_exchange", lambda: exchange)

    server = PoE2BuildOptimizerMCP()
    handler = server.server.request_handlers[types.ListToolsRequest]
    listed = await handler(types.ListToolsRequest(method="tools/list"))
    assert {"currency_price", "market_trend"} <= {t.name for t in listed.root.tools}

    price = await server.handle_call_tool("currency_price", {"item": "Divine Orb"})
    assert "Exalted Orb" in price[0].text and "web.poecdn.com" in price[0].text
    trend = await server.handle_call_tool("market_trend", {"hours": 2})
    assert "Rising" in trend[0].text


# --- ranking by price --------------------------------------------------------


async def test_trend_ranks_by_price_and_drops_thin_markets(tmp_path):
    # omen: same item volume, twice the Divine paid -> price +100%
    exchange, _ = make(
        tmp_path, {HOUR: snapshot(HOUR, scaled(1, 2)), HOUR - 3600: snapshot(HOUR - 3600)}
    )
    text = await exchange.trend_report(hours=2, rank_by="price")
    rising = text.split("Rising price")[1].split("Falling price")[0]
    assert OMEN in rising and "+100%" in rising
    assert "at least 10 Divine Orb/h" in text  # the default filter

    # 5,745 Divine/h in the older half is below the bar: one thin side excludes it
    assert OMEN not in await exchange.trend_report(hours=2, rank_by="price", min_volume=6000)
    assert OMEN in await exchange.trend_report(hours=2, rank_by="price", min_volume=5000)


async def test_default_volume_bar_is_converted_to_the_quote(tmp_path):
    exchange, _ = make(tmp_path, {HOUR: snapshot(HOUR), HOUR - 3600: snapshot(HOUR - 3600)})
    rate = cx.trend_rows(await _loaded(exchange), LEAGUE, EXALTED)[DIVINE]["rate_after"]
    text = await exchange.trend_report(hours=2, rank_by="price", quote="exalted")
    assert f"at least {10 * rate:,.0f} Exalted Orb/h" in text


async def _loaded(exchange):
    return (await exchange.load(hours=2))[0]


async def test_bad_rank_and_volume_arguments_get_a_hint(tmp_path):
    exchange, feed = make(tmp_path, {})
    assert "rank_by" in await exchange.trend_report(rank_by="hype")
    for bad in ("lots", "nan", float("inf")):
        assert "numbers" in await exchange.trend_report(min_volume=bad)
    assert feed.requests == []


async def test_current_league_is_the_busiest_challenge_league(tmp_path):
    exchange, _ = make(tmp_path, {HOUR: snapshot(HOUR)})
    assert await exchange.current_league() == LEAGUE
    empty, _ = make(tmp_path / "b", {})
    assert await empty.current_league() is None


async def test_poe2_league_env_overrides_the_busiest_league(tmp_path, monkeypatch):
    exchange, _ = make(tmp_path, {HOUR: snapshot(HOUR)})
    monkeypatch.setenv("POE2_LEAGUE", "Pinned League")
    assert await exchange.current_league() == "Pinned League"
    assert "Unknown league 'Pinned League'" in await exchange.price_report("divine")
