"""validate_item_mods rules on real repoe-fork 0.5.5.10 records (trimmed fixture),
plus handler checks on the active data/game."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import pytest_asyncio

from src import mod_data

ROOT = Path(__file__).resolve().parent.parent
FIXTURE = ROOT / "tests" / "fixtures" / "crafting_mods_0_5_5_10.json"


@pytest.fixture(scope="module")
def data():
    raw = json.loads(FIXTURE.read_text(encoding="utf-8"))
    bases = {}
    for b in raw["base_items"]:
        bases[b["id"].lower()] = b
        bases[b["name"].lower()] = b
    return {
        "mods": {m["mod_id"]: m for m in raw["mods"]},
        "bases": bases,
        "craft_source": "fixture",
    }


def rules(result):
    return {v["rule"] for v in result["violations"]}


# --- impossible items ------------------------------------------------------


def test_two_mods_of_one_group(data):
    r = mod_data.validate_mods(["IncreasedLife7", "IncreasedLife5"], data, base="Iron Ring")
    assert r["verdict"] == "INVALID" and rules(r) == {"group"}


def test_mod_of_another_base(data):
    # Strength rolls on rings/armour/maces; a wand has only 'default' (weight 0).
    r = mod_data.validate_mods(["Strength1"], data, base="Withered Wand")
    assert r["verdict"] == "INVALID" and rules(r) == {"base"}


def test_first_matching_tag_decides(data):
    # IncreasedEnergyShield1 lists ring:0 before default; a ring cannot get it.
    r = mod_data.validate_mods(["IncreasedEnergyShield1"], data, base="Iron Ring")
    assert rules(r) == {"base"} and "'ring' has weight 0" in r["violations"][0]["reason"]


def test_four_prefixes_on_rare(data):
    ids = ["IncreasedLife7", "IncreasedMana4", "AddedPhysicalDamage3", "AddedFireDamage3"]
    r = mod_data.validate_mods(ids, data, base="Iron Ring", rarity="rare")
    assert r["verdict"] == "INVALID" and rules(r) == {"affix_limit"}
    assert r["prefixes"] == 4


def test_two_prefixes_on_magic(data):
    r = mod_data.validate_mods(["IncreasedLife7", "IncreasedMana4"], data, rarity="magic")
    assert "affix_limit" in rules(r)


def test_mod_above_item_level(data):
    r = mod_data.validate_mods(["IncreasedLife8"], data, base="Iron Ring", item_level=50)
    assert r["verdict"] == "INVALID" and rules(r) == {"item_level"}


def test_unknown_mod_and_special_domains(data):
    r = mod_data.validate_mods(["NoSuchMod", "EssenceGrantedPassive", "MapAbyssalOverrun"], data)
    assert {"exists", "essence", "domain"} <= rules(r)


# --- possible items --------------------------------------------------------


def test_valid_rare_ring(data):
    r = mod_data.validate_mods(
        ["IncreasedLife7", "IncreasedMana4", "FireResist3", "Strength1"],
        data,
        base="Iron Ring",
        item_level=83,
    )
    assert r["verdict"] == "VALID", r["violations"]


def test_valid_magic_belt(data):
    r = mod_data.validate_mods(
        ["IncreasedLife5", "Strength1"], data, base="Heavy Belt", rarity="magic"
    )
    assert r["verdict"] == "VALID", r["violations"]


# --- honest gaps -----------------------------------------------------------


def test_without_base_is_not_confirmed(data):
    r = mod_data.validate_mods(["IncreasedLife7", "FireResist3"], data)
    assert r["verdict"] == "NOT CONFIRMED" and r["unchecked"]


def test_without_groups_data_is_not_confirmed(data):
    bare = {
        k: {"mod_id": k, **{f: v for f, v in m.items() if f not in mod_data.CRAFT_FIELDS}}
        for k, m in data["mods"].items()
    }
    r = mod_data.validate_mods(
        ["IncreasedLife7", "IncreasedLife5"], {"mods": bare, "bases": {}, "craft_source": None}
    )
    assert r["verdict"] == "NOT CONFIRMED"
    assert any("groups" in u for u in r["unchecked"])


# --- handler on the active data/game ---------------------------------------


@pytest_asyncio.fixture(scope="module")
async def mcp():
    from src.mcp_server import PoE2BuildOptimizerMCP

    instance = PoE2BuildOptimizerMCP()
    await instance.initialize()
    yield instance
    await instance.cleanup()


@pytest.mark.asyncio
async def test_handler_reports_violations_with_reasons(mcp):
    r = await mcp._handle_validate_item_mods(
        {"mod_ids": ["IncreasedLife7", "IncreasedLife7", "Strength1"], "item_level": 20}
    )
    text = r[0].text
    assert "**Verdict:** INVALID" in text
    assert "[item_level]" in text and "[group]" in text


@pytest.mark.asyncio
async def test_handler_uses_dump_for_base_when_present(mcp):
    data = mod_data.load_crafting_data(ROOT / "data" / "game")
    if data["craft_source"] is None or not data["bases"]:
        pytest.skip("no repoe-fork dump in data/game/versions/ (scripts/fetch_repoe_data.py)")
    r = await mcp._handle_validate_item_mods({"mod_ids": ["Strength1"], "base": "Withered Wand"})
    assert "INVALID" in r[0].text and "[base]" in r[0].text
