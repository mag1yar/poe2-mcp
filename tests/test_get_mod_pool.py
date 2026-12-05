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
    monkeypatch.setattr(mcp_server, "_load_coe_weights", lambda _: None)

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
@pytest.mark.parametrize(
    "language, base_type, warns",
    [("ru", "Железное кольцо", False), ("ru", "Gold Ring", True), ("en", "Gold Ring", True)],
)
async def test_base_mismatch_warning_by_language(handler, monkeypatch, language, base_type, warns):
    from src.parsers import item_text_parser

    parsed = {"rarity": "Rare", "mods": [], "language": language, "base_type": base_type}
    monkeypatch.setattr(item_text_parser, "parse_item_text", lambda _: parsed)
    text = await handler(base="Iron Ring", ilvl=83, item_text="x")
    assert ("item text is for base" in text) is warns


@pytest.mark.asyncio
async def test_available_mods_item_class_is_exact(data, monkeypatch):
    from src import mcp_server

    # as load_crafting_data does: every base under its name and its id
    bases = {**data["bases"], **{b["id"].lower(): b for b in data["bases"].values()}}
    monkeypatch.setattr(mcp_server, "_load_crafting_data", lambda _: {**data, "bases": bases})
    monkeypatch.setattr(mcp_server, "_load_spawn_tags", lambda _: {"x": ["ring"]})
    monkeypatch.setattr(mcp_server, "_available_spawn_tags", lambda _: ["ring"])
    server = mcp_server.PoE2BuildOptimizerMCP.__new__(mcp_server.PoE2BuildOptimizerMCP)
    args = {"generation_type": "PREFIX", "item_class": "Ring", "limit": 200}
    text = (await server._handle_get_available_mods(args))[0].text
    ring_ids = {b["id"] for b in bases.values() if "ring" in b["tags"]}
    assert f"at least one of {len(ring_ids)} bases with this tag" in text
    assert "### IncreasedLife\n" in text
    assert "### IncreasedEnergyShield\n" not in text  # ring has weight 0
    assert "### JewelAccuracy\n" not in text  # another domain


@pytest.mark.asyncio
async def test_handler_errors(handler):
    assert "unknown base" in await handler(base="Iron Rng", ilvl=83)
    assert "ilvl" in await handler(base="Iron Ring")


def test_tool_is_registered():
    source = (ROOT / "src" / "mcp_server.py").read_text(encoding="utf-8")
    assert 'name="get_mod_pool"' in source and 'name == "get_mod_pool"' in source


# --- Craft of Exile weights (task 3.5.13) ---------------------------------

COE = {
    "source": "Craft of Exile (craftofexile.com)",
    "url": "https://www.craftofexile.com/json/poe2/main/poec_data.json?v=1",
    "version": "1",
    "fetched_at": "2026-12-05",
    "estimated": True,
    "bases": {"Iron Ring": "1"},
    "weights": {
        "IncreasedLife7": {"1": 1000},
        "IncreasedMana4": {"1": 1000, "2": 5},
        "FireResist3": {"1": 1000},
    },
}


def test_pool_chances_divides_by_weighted_pool(data):
    prefixes = [m for ms in pool(data, "Iron Ring")["pool"]["PREFIX"].values() for m in ms]
    ch = mod_data.pool_chances(prefixes, COE, "Iron Ring")
    assert ch["weights"] == {"IncreasedLife7": 1000, "IncreasedMana4": 1000}
    assert ch["chances"] == {"IncreasedLife7": 0.5, "IncreasedMana4": 0.5}
    assert "IncreasedLife5" in ch["missing"]
    assert mod_data.pool_chances(prefixes, COE, "Gold Ring") is None
    assert mod_data.pool_chances(prefixes, None, "Iron Ring") is None


@pytest.mark.asyncio
async def test_handler_shows_estimated_chances(handler, monkeypatch):
    from src import mcp_server

    monkeypatch.setattr(mcp_server, "_load_coe_weights", lambda _: COE)
    text = await handler(base="Iron Ring", ilvl=83)
    assert (
        "Chances are a community estimate (Craft of Exile, data version 1, fetched 2026-12-05)"
        in text
    )
    assert "not game data" in text and "Weights unknown" not in text
    assert "(`IncreasedLife7`), ilvl 46, weight 1000, chance 50.0%" in text
    assert "(`FireResist3`), ilvl 24, weight 1000, chance 100.0%" in text
    assert "no CoE weight" in text and "have no CoE weight" in text
    assert COE["url"] in text


def _load_script():
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "fetch_coe_weights", ROOT / "scripts" / "fetch_coe_weights.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_match_coe_tiers_to_mod_ids():
    script = _load_script()

    def mod(mod_id, groups, ilvl, ranges, tags=("ring",), kind="PREFIX"):
        stats = [{"min_value": a, "max_value": b} for a, b in ranges]
        sw = [{"tag": t, "weight": 1} for t in tags] + [{"tag": "default", "weight": 0}]
        return {
            "mod_id": mod_id,
            "generation_type_name": kind,
            "groups": groups,
            "level_requirement": ilvl,
            "stats": stats,
            "spawn_weights": sw,
        }

    mods = {
        m["mod_id"]: m
        for m in (
            mod("Life1", ["Life"], 1, [(10, 19)]),
            mod("Regen1", ["Regen"], 1, [(60, 120)], kind="SUFFIX"),  # per minute
            mod("Acc1", ["Acc"], 1, [(5, 9)]),
            mod("LocalAcc1", ["Acc"], 1, [(5, 9)]),  # same key and ranges: ambiguous
            mod("Armour1", ["Life"], 1, [(10, 19)], tags=("body_armour",)),  # not on rings
        )
    }

    def tier(ilvl, w, nv):
        return {"ilvl": str(ilvl), "weighting": str(w), "nvalues": json.dumps(nv)}

    poecd = {
        "modifiers": {
            "seq": [
                {"id_modifier": "1", "affix": "prefix", "id_mgroup": "1", "modgroups": '["Life"]'},
                {"id_modifier": "2", "affix": "suffix", "id_mgroup": "1", "modgroups": '["Regen"]'},
                {"id_modifier": "3", "affix": "prefix", "id_mgroup": "1", "modgroups": '["Acc"]'},
                {"id_modifier": "4", "affix": "prefix", "id_mgroup": "1", "modgroups": '["None"]'},
                {"id_modifier": "5", "affix": "prefix", "id_mgroup": "13", "modgroups": '["Life"]'},
            ]
        },
        "tiers": {
            "1": {"1": [tier(1, 1000, [[10, 19]])]},
            "2": {"1": [tier(1, 250, [[1, 2]])]},
            "3": {"1": [tier(1, 500, [[5, 9]])]},
            "4": {"1": [tier(1, 100, [[1, 1]])]},
            "5": {"1": [tier(1, 7, [[10, 19]])]},  # essence group: skipped
        },
        "bitems": {"seq": [{"name_bitem": "Iron Ring", "id_base": "1"}]},
    }
    bases = {"iron ring": {"tags": ["ring", "default"]}}
    weights, names, stats = script.match(poecd, mods, bases)
    assert weights == {"Life1": {"1": 1000}, "Regen1": {"1": 250}}
    assert names == {"Iron Ring": "1"}
    assert stats == {
        "matched": 1,
        "matched, ranges scaled or rounded": 1,
        "ambiguous: several mod ids": 1,
        "no mod id": 1,
    }


def test_committed_coe_file_is_marked_estimated():
    coe = mod_data.load_coe_weights(ROOT / "data" / "game")
    if coe is None:
        pytest.skip("no data/game/mods/coe_weights.json")
    assert coe["estimated"] is True
    assert coe["source"].startswith("Craft of Exile") and coe["version"] in coe["url"]
    assert coe["fetched_at"] and coe["weights"] and coe["bases"]
