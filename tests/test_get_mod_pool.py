"""get_mod_pool: real 0.5.5.10 crafting fields (fixture) over the active mods.json stats."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from src import mod_data

ROOT = Path(__file__).resolve().parent.parent
FIXTURE = ROOT / "tests" / "fixtures" / "crafting_mods_0_5_5_10.json"


@pytest.fixture(scope="module")
def data():
    raw = json.loads(FIXTURE.read_text(encoding="utf-8"))
    active = json.loads((ROOT / "data/game/mods/mods.json").read_text(encoding="utf-8"))
    active = {m["mod_id"]: m for m in active["mods"]}
    bases = {b["name"].lower(): b for b in raw["base_items"]}
    return {
        "mods": {m["mod_id"]: {**active.get(m["mod_id"], {}), **m} for m in raw["mods"]},
        "bases": bases,
        "mods_source": "data/game/mods/mods.json",
        "craft_source": "fixture",
        "bases_source": "fixture",
    }


def pool(data, base, ilvl=83, existing=()):
    return mod_data.mod_pool(data, data["bases"][base.lower()], ilvl, list(existing))


def ids(result, kind):
    return {m["mod_id"] for tiers in result["pool"][kind].values() for m in tiers}


def test_ring(data):
    r = pool(data, "Iron Ring")
    assert {"IncreasedLife7", "IncreasedMana4"} <= ids(r, "PREFIX")
    assert {"FireResist3", "Strength1"} <= ids(r, "SUFFIX")
    assert "IncreasedEnergyShield1" not in ids(r, "PREFIX")  # ring has weight 0
    assert "JewelAccuracy" not in ids(r, "PREFIX") | ids(r, "SUFFIX")
    assert r["free"] == (3, 3)


def test_jewel(data):
    r = pool(data, "Emerald", existing=[])
    found = ids(r, "PREFIX") | ids(r, "SUFFIX")
    assert "JewelAccuracy" in found and "IncreasedLife7" not in found
    assert r["free"] is None  # rare jewel limits are not modelled


def test_flask(data):
    r = mod_data.mod_pool(data, data["bases"]["lesser life flask"], 83, [], rarity="magic")
    assert "FlaskChargesAddedIncreasePercent1" in ids(r, "PREFIX") | ids(r, "SUFFIX")
    assert "IncreasedLife7" not in ids(r, "PREFIX")
    assert r["free"] == (1, 1)


def test_occupied_group_is_excluded(data):
    r = pool(data, "Iron Ring", existing=["IncreasedLife5"])
    assert not {"IncreasedLife5", "IncreasedLife7"} & ids(r, "PREFIX")
    assert r["occupied"] == {"IncreasedLife": "IncreasedLife5"}
    assert r["free"] == (2, 3)


def test_ilvl_cuts_high_tiers(data):
    r = pool(data, "Iron Ring", ilvl=40)
    assert "IncreasedLife5" in ids(r, "PREFIX")
    assert "IncreasedLife7" not in ids(r, "PREFIX")
    assert "IncreasedLife7" in {m["mod_id"] for m in r["too_high"]["PREFIX"]["IncreasedLife"]}


def test_unknown_existing_mod(data):
    assert pool(data, "Iron Ring", existing=["NoSuchMod"])["unknown"] == ["NoSuchMod"]


@pytest.fixture
def handler(data, monkeypatch):
    from src import mcp_server

    monkeypatch.setattr(mcp_server, "_load_crafting_data", lambda _: data)

    async def call(**args):
        server = mcp_server.PoE2BuildOptimizerMCP.__new__(mcp_server.PoE2BuildOptimizerMCP)
        return (await server._handle_get_mod_pool(args))[0].text

    return call


@pytest.mark.asyncio
async def test_handler_output(handler):
    text = await handler(base="Iron Ring", ilvl=40, existing_mods=["FireResist3"])
    assert "Weights unknown: the data only has 0/1" in text
    assert "base_maximum_life 60..69" in text  # IncreasedLife5 range from mods.json
    assert "occupied by FireResist3" in text
    assert "needs ilvl 46" in text  # IncreasedLife7
    assert "domain 'misc'" not in text  # the jewel mod matches no ring tag


@pytest.mark.asyncio
async def test_handler_takes_mods_from_item_text(handler, monkeypatch):
    from src.parsers import item_text_parser

    parsed = {
        "rarity": "Rare",
        "mods": [
            {
                "type": "prefix",
                "text": "+90 to maximum Life",
                "match": {"mod_id": "IncreasedLife7"},
            },
            {"type": "suffix", "text": "mystery", "match": None},
            {"type": "implicit", "text": "implicit line", "match": None},
        ],
    }
    monkeypatch.setattr(item_text_parser, "parse_item_text", lambda _: parsed)
    text = await handler(base="Iron Ring", ilvl=83, item_text="x")
    assert "occupied by IncreasedLife7" in text
    assert "mystery" in text and "implicit line" not in text
    assert "Free slots (rare): prefixes 2, suffixes 2" in text


@pytest.mark.asyncio
async def test_plain_copy_of_full_magic_flask(handler):
    # plain Ctrl+C: two explicit lines, neither says prefix or suffix (review 5.1 #1)
    corpus = ROOT / "tests" / "fixtures" / "item_text" / "magic_life_flask.txt"
    text = await handler(
        base="Lesser Life Flask", ilvl=66, item_text=corpus.read_text(encoding="utf-8")
    )
    assert "Free slots (magic): not determined, at most 1 in total" in text
    assert "prefixes 1, suffixes 1" not in text
    assert "item text is for base 'Ultimate Life Flask'" in text


@pytest.mark.asyncio
async def test_plain_copy_with_one_slot_left_is_full(handler, monkeypatch):
    from src.parsers import item_text_parser

    mods = [{"type": "explicit", "text": "mystery", "match": None}]
    monkeypatch.setattr(
        item_text_parser, "parse_item_text", lambda _: {"rarity": "Magic", "mods": mods}
    )
    text = await handler(
        base="Lesser Life Flask",
        ilvl=66,
        item_text="x",
        existing_mods=["FlaskChargesAddedIncreasePercent1"],
    )
    assert "Free slots (magic): prefixes 0, suffixes 0" in text


@pytest.mark.asyncio
async def test_handler_errors(handler):
    assert "unknown base" in await handler(base="Iron Rng", ilvl=83)
    assert "ilvl" in await handler(base="Iron Ring")


def test_tool_is_registered():
    source = (ROOT / "src" / "mcp_server.py").read_text(encoding="utf-8")
    assert 'name="get_mod_pool"' in source and 'name == "get_mod_pool"' in source
