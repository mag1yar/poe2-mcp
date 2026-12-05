"""craft_profit: cost, break-even and p90 on made-up prices (no network)."""

from __future__ import annotations

import pytest

from src import craft_profit
from src.api import currency_exchange as cx
from tests.test_craft_sim import COE, DATA

EX, DIV = cx.QUOTES["exalted"], cx.QUOTES["divine"]
OMEN = "Metadata/Items/Currency/OmenSinistralExaltation"
NAMES = {EX: "Exalted Orb", DIV: "Divine Orb", OMEN: "Omen of Sinistral Exaltation"}


def market(a, b, sold_a, paid_b, league="Test League"):
    return {
        "league": league,
        "market_pair": [a, b],
        "volume_traded": {a: sold_a, b: paid_b},
        "lowest_ratio": {},
        "highest_ratio": {},
        "highest_stock": {},
    }


class FakeExchange:
    def __init__(self, markets):
        self.markets = markets

    async def load(self, hours, only_newest=False):
        return {3600 * 500000: self.markets}, ""


@pytest.fixture(autouse=True)
def names(monkeypatch):
    monkeypatch.setattr(cx, "item_name", lambda i: NAMES.get(i, i))


def test_profit_math():
    r = craft_profit.profit(0.1, 2.0, 30.0)
    assert r["cost_mean"] == pytest.approx(20)  # 2 / 0.1
    assert r["attempts"]["median"] == 7 and r["cost_median"] == 14
    assert r["attempts"]["p90"] == 22 and r["cost_p90"] == 44  # ceil(ln 0.1 / ln 0.9)
    assert r["break_even_price"] == pytest.approx(20)
    assert r["profit_mean"] == pytest.approx(10) and r["profit_p90"] == pytest.approx(-14)
    assert r["break_even_chance"] == pytest.approx(2 / 30)
    assert r["affordable_attempts"] == 15
    assert r["chance_in_budget"] == pytest.approx(1 - 0.9**15)
    assert craft_profit.profit(0, 2.0, 30.0) is None
    free = craft_profit.profit(0.5, 0.0, 10.0)
    assert free["chance_in_budget"] == 1.0 and free["affordable_attempts"] is None


def test_names():
    assert craft_profit.currency_name("greater_exalted") == "Greater Exalted Orb"
    assert craft_profit.currency_name("annulment") == "Orb of Annulment"
    assert craft_profit.omen_name("sinistral_exaltation") == "Omen of Sinistral Exaltation"


async def test_exchange_prices_direct_and_through_divine():
    # 10 omens sold for 40 ex -> 4 ex; 2 omens for 1 divine and 1 divine = 300 ex -> 150 ex
    direct = FakeExchange([market(OMEN, EX, 10, 40)])
    prices, league, _ = await craft_profit.exchange_prices(
        ["Omen of Sinistral Exaltation", "Exalted Orb"], None, "exalted", direct
    )
    assert league == "Test League"
    assert prices == {"Omen of Sinistral Exaltation": 4.0, "Exalted Orb": 1.0}
    via = FakeExchange([market(OMEN, DIV, 2, 1), market(EX, DIV, 300, 1)])
    prices, _, _ = await craft_profit.exchange_prices(
        ["Omen of Sinistral Exaltation", "Chaos Orb"], None, "exalted", via
    )
    assert prices["Omen of Sinistral Exaltation"] == pytest.approx(150)
    assert prices["Chaos Orb"] is None


async def test_handler(monkeypatch):
    from src import mcp_server

    monkeypatch.setattr(mcp_server, "_load_crafting_data", lambda _: DATA)
    monkeypatch.setattr(mcp_server, "_load_coe_weights", lambda _: COE)
    monkeypatch.setattr(cx, "default_exchange", lambda: FakeExchange([market(OMEN, EX, 10, 40)]))
    server = mcp_server.PoE2BuildOptimizerMCP.__new__(mcp_server.PoE2BuildOptimizerMCP)
    args = {
        "currency": "exalted",
        "omens": ["sinistral_exaltation"],
        "base": "Test Ring",
        "ilvl": 83,
        "target": ["Life"],
        "sell_price": 8,
    }
    # prefixes only: Life 400 / 500 = 80%; attempt = 1 ex + 4 ex omen = 5 ex
    text = (await server._handle_craft_profit(args))[0].text
    assert "**Total: 5.00 exalted**" in text and "chance per attempt 80.00%" in text
    assert "| mean | 1.2 | **6.25** |" in text  # 5 / 0.8
    assert "| 90% done within | 2 | 10.00 |" in text  # ceil(ln 0.1 / ln 0.2) = 2
    assert "profitable on average" in text and "+1.75 exalted" in text
    assert "break even: 62.50%" in text and "not given, counted as 0" in text

    text = (await server._handle_craft_profit({**args, "sell_price": 3}))[0].text
    assert "NOT profitable" in text and "never pays off" in text

    # own prices override the exchange; no sell price -> ask for it
    own = {**args, "prices": {"exalted": 2, "Omen of Sinistral Exaltation": 6}}
    del own["sell_price"]
    text = (await server._handle_craft_profit(own))[0].text
    assert (
        "**Total: 8.00 exalted**" in text and "Break-even sale price (mean cost): **10.00" in text
    )
    assert "No sale price given" in text

    # no market and no own price -> ask for the price
    chaos = {**args, "currency": "chaos", "omens": [], "existing_mods": ["ManaA"]}
    text = (await server._handle_craft_profit(chaos))[0].text
    assert text.startswith("No exchange price for Chaos Orb") and "'chaos': 1.0" in text


def test_tool_is_registered():
    from pathlib import Path

    source = (Path(__file__).resolve().parent.parent / "src" / "mcp_server.py").read_text(
        encoding="utf-8"
    )
    assert 'name="craft_profit"' in source and 'name == "craft_profit"' in source


def test_restore_is_paid_after_failures_only():
    # attempt 2, restore 1, p = 0.5: mean 2 tries -> 2*2 + 1*1 = 5; p90 = 4 tries -> 8 + 3 = 11
    r = craft_profit.profit(0.5, 2.0, 9.0, restore=1.0)
    assert r["cost_mean"] == pytest.approx(5) and r["cost_p90"] == pytest.approx(11)
    assert r["break_even_chance"] == pytest.approx(3 / 10)  # 3 / p - 1 <= 9
    assert r["affordable_attempts"] == 3  # 3 tries cost 8, 4 cost 11
    assert craft_profit.profit(1.0, 2.0, 2.0, restore=5.0)["cost_mean"] == 2  # no failure


def server_with(monkeypatch):
    from src import mcp_server

    monkeypatch.setattr(mcp_server, "_load_crafting_data", lambda _: DATA)
    monkeypatch.setattr(mcp_server, "_load_coe_weights", lambda _: COE)
    monkeypatch.setattr(cx, "default_exchange", lambda: FakeExchange([market(OMEN, EX, 10, 40)]))
    return mcp_server.PoE2BuildOptimizerMCP.__new__(mcp_server.PoE2BuildOptimizerMCP)


async def test_target_already_on_item_gives_no_verdict(monkeypatch):
    server = server_with(monkeypatch)
    args = {"currency": "exalted", "base": "Test Ring", "ilvl": 83, "sell_price": 100}
    text = (
        await server._handle_craft_profit({**args, "existing_mods": ["LifeA"], "target": ["Life"]})
    )[0].text
    assert "already on the item (LifeA)" in text and "profitable" not in text
    # a higher tier is still a real target: LifeA (level 1) does not count
    text = (
        await server._handle_craft_profit(
            {**args, "existing_mods": ["FireA"], "target": ["Life"], "target_min_level": 40}
        )
    )[0].text
    assert (
        "already on the item" not in text and "chance per attempt 12.50%" in text
    )  # LifeB 100 / 800 (Fire taken)


async def test_unmatched_mod_gives_no_confident_verdict(monkeypatch):
    from src.parsers import item_text_parser

    server = server_with(monkeypatch)
    parsed = {
        "rarity": "Rare",
        "base_type": "Test Ring",
        "item_level": 83,
        "mods": [{"type": "prefix", "text": "+5 to Something", "match": None}],
    }
    monkeypatch.setattr(item_text_parser, "parse_item_text", lambda _: parsed)
    args = {"currency": "exalted", "item_text": "x", "target": ["Fire"], "sell_price": 100}
    text = (await server._handle_craft_profit(args))[0].text
    head = text.split("## Cost of one attempt")[0]
    assert "**NOT CONFIRMED:**" in head and "+5 to Something" in head
    assert "community estimate" in head
    assert "Verdict at 100.00 exalted: NOT CONFIRMED" in text


async def test_bad_prices_are_refused(monkeypatch):
    server = server_with(monkeypatch)
    args = {"currency": "exalted", "base": "Test Ring", "ilvl": 83, "target": ["Life"]}
    for extra in ({"sell_price": 0}, {"restore_cost": -1}, {"prices": {"exalted": -2}}):
        text = (await server._handle_craft_profit({**args, **extra}))[0].text
        assert text.startswith("Error:"), extra
