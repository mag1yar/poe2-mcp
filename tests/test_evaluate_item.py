"""evaluate_item on real Ctrl+C samples; every price source is replaced (no network)."""

import json
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import pytest

from src.api import currency_exchange as cx
from src.api import ninja_prices, trade_api
from src.api.item_value import category, rare_filters
from src.mcp_server import PoE2BuildOptimizerMCP
from src.parsers.item_text_parser import parse_item_text
from tests.test_trade_api import Recorder, make_api

SAMPLES = Path(__file__).parent / "fixtures" / "item_text"
LEAGUE = "Forbidden Rites"


def sample(name: str) -> str:
    return (SAMPLES / name).read_text(encoding="utf-8")


@pytest.fixture
def server(monkeypatch):
    monkeypatch.setattr(trade_api.settings, "POESESSID", None)
    asked = []

    async def league():
        return LEAGUE

    async def ninja(item, league, category=None):
        asked.append(("ninja", item, league))
        return f"# {item} - {league}\n- {item} (Armoured Cap, corrupted): 120.00 Exalted\n"

    async def exchange_price(item, league=None):
        asked.append(("exchange", item, league))
        return f"# {item} - {league}\n- 1 {item} = 3 Exalted Orb\n"

    exchange = SimpleNamespace(current_league=league, price_report=exchange_price)
    monkeypatch.setattr(cx, "default_exchange", lambda: exchange)
    monkeypatch.setattr(ninja_prices, "default_prices", lambda: SimpleNamespace(report=ninja))
    srv = PoE2BuildOptimizerMCP()
    srv.trade_api = trade_api.TradeAPI(poesessid=None)
    srv.asked = asked
    return srv


async def evaluate(server, text, **args):
    out = await server.handle_call_tool("evaluate_item", {"text": text, **args})
    return out[0].text


async def test_unique_goes_to_poe_ninja_with_its_variant(server):
    text = await evaluate(server, sample("ctrlc-en-helmet-unique-alphas-howl.txt"))
    assert server.asked == [("ninja", "Alpha's Howl", LEAGUE)]
    assert "120.00 Exalted" in text
    assert "base `Armoured Cap`, corrupted" in text
    assert "Corrupted: it cannot be crafted further" in text
    assert "## How sure" in text and "not sales" in text
    assert "trade2" not in text  # no trade search for a unique


async def test_rare_ring_without_cookie_gives_a_filtered_link(server):
    text = await evaluate(server, sample("ctrlc-en-ring-rare.txt"))
    assert server.asked == []  # no price source is asked for a rare
    assert "cannot be priced without trade listings" in text
    url = next(w for w in text.split() if w.startswith("https://www.pathofexile.com/trade2/"))
    query = json.loads(parse_qs(urlparse(url).query)["q"][0])["query"]
    assert query["type"] == "Amethyst Ring"
    assert query["filters"]["misc_filters"]["filters"]["ilvl"] == {"min": 82}
    mins = [f["value"]["min"] for f in query["stats"][0]["filters"]]
    assert mins == [27, 102, 21, 11]  # the four Tier 1 mods, 90% of each roll
    assert "## Mod check" in text and "Verdict" in text


async def test_rare_with_cookie_lists_listings(server):
    server.trade_api = make_api(Recorder())
    text = await evaluate(server, sample("ctrlc-en-ring-rare.txt"), league="Standard")
    assert "Found" in text and "cheapest" in text
    assert "asking prices of similar items" in text
    await server.trade_api.close()


async def test_russian_crossbow_is_searched_within_its_class(server):
    text = await evaluate(server, sample("ctrlc-ru-crossbow-rare.txt"))
    assert "searching the whole 'Самострелы' class (weapon.crossbow)" in text
    assert "Adds # to # Cold Damage (T1)" in text
    query = json.loads(text.split("```json")[1].split("```")[0])["query"]
    assert "type" not in query and len(query["stats"][0]["filters"]) == 4
    category = query["filters"]["type_filters"]["filters"]["category"]
    assert category == {"option": "weapon.crossbow"}


async def test_too_few_comparable_mods_make_no_search(server):
    # the ring with only two of its six explicit mods left
    lines = sample("ctrlc-en-ring-rare.txt").splitlines()
    cut = next(i for i, ln in enumerate(lines) if '"Shocking"' in ln)
    server.trade_api = make_api(rec := Recorder())
    text = await evaluate(server, "\n".join(lines[: cut + 2]) + "\n", league="Standard")
    assert rec.requests == []
    assert "no comparable filters" in text and "no automatic search" in text
    assert "Estimate" not in text
    await server.trade_api.close()


def test_item_class_to_trade_category():
    assert category("Самострелы", "ru") == "weapon.crossbow"
    assert category("Кольца", "ru") == "accessory.ring"
    assert category("Боевые посохи", "ru") == "weapon.warstaff"
    assert category("Посохи", "ru") == "weapon.staff"
    assert category("Crossbows", "en") == "weapon.crossbow"
    assert category("Неизвестное", "ru") is None


def test_filter_rule_takes_top_tiers_within_bounds():
    item = parse_item_text(sample("ctrlc-en-crossbow-rare.txt"))
    filters, chosen, _ = rare_filters(item)
    assert 3 <= len(chosen) <= 6
    assert [m["tier"] for m in chosen] == sorted(m["tier"] for m in chosen)
    # "Adds 119 to 170": the trade site compares the average, 144.5 * 0.9
    assert filters["stats"][0]["min"] == 130


async def test_currency_goes_to_the_exchange(server):
    text = await evaluate(server, sample("currency_rune.txt"))
    assert server.asked and server.asked[0][0] == "exchange"
    assert "Fairly sure: Currency Exchange" in text
