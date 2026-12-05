"""craft_sim: exact chances on a tiny made-up pool with known answers."""

from __future__ import annotations

from pathlib import Path

import pytest

from src import craft_sim

ROOT = Path(__file__).resolve().parent.parent

# mod_id: (kind, group, level, weight, tags); total weight 1000
POOL = {
    "LifeA": ("PREFIX", "Life", 1, 300, ["life"]),
    "LifeB": ("PREFIX", "Life", 40, 100, ["life"]),
    "ManaA": ("PREFIX", "Mana", 1, 100, ["mana"]),
    "FireA": ("SUFFIX", "Fire", 1, 200, ["fire", "elemental"]),
    "ColdA": ("SUFFIX", "Cold", 50, 300, ["cold", "elemental"]),
}
BASE = {"id": "TestRing", "name": "Test Ring", "tags": ["ring", "default"], "domain": "item"}
DATA = {
    "mods": {
        mod_id: {
            "mod_id": mod_id,
            "generation_type_name": kind,
            "domain_name": "item",
            "groups": [group],
            "level_requirement": lvl,
            "implicit_tags": tags,
            "spawn_weights": [{"tag": "ring", "weight": 1}],
            "text": f"{group} mod",
        }
        for mod_id, (kind, group, lvl, _, tags) in POOL.items()
    },
    "bases": {"test ring": BASE},
    "craft_source": "test",
}
COE = {
    "url": "https://example.invalid/coe",
    "version": "1",
    "fetched_at": "2026-12-05",
    "bases": {"Test Ring": "1"},
    "weights": {mod_id: {"1": spec[3]} for mod_id, spec in POOL.items()},
}


def sim(currency, existing=(), rarity="rare", omens=(), ilvl=83, **kw):
    return craft_sim.simulate(DATA, COE, BASE, ilvl, list(existing), rarity, currency, omens, **kw)


def total(r):
    return sum(p for p, _ in r["outcomes"])


def test_exalted_chances_are_weight_shares():
    r = sim("exalted")
    assert r["error"] is None
    assert total(r) == pytest.approx(1)
    assert r["added"] == pytest.approx({k: v[3] / 1000 for k, v in POOL.items()})
    assert craft_sim.target_chance(r, DATA, ["Life"]) == pytest.approx(0.4)
    assert craft_sim.target_chance(r, DATA, ["Life"], min_level=40) == pytest.approx(0.1)


def test_prefix_omen_excludes_suffixes():
    r = sim("exalted", omens=["sinistral_exaltation"])
    assert total(r) == pytest.approx(1)
    assert set(r["added"]) == {"LifeA", "LifeB", "ManaA"}
    assert r["added"]["LifeA"] == pytest.approx(300 / 500)


def test_greater_and_perfect_minimum_level():
    r = sim("greater_exalted")  # min level 35: LifeB (100) and ColdA (300)
    assert r["added"] == pytest.approx({"LifeB": 0.25, "ColdA": 0.75})
    r = sim("perfect_exalted")  # min level 50: ColdA only
    assert r["added"] == pytest.approx({"ColdA": 1})
    r = sim("exalted", min_mod_level=45)
    assert r["added"] == pytest.approx({"ColdA": 1})


def test_ilvl_and_taken_group_shrink_the_pool():
    assert set(sim("exalted", ilvl=45)["added"]) == {"LifeA", "LifeB", "ManaA", "FireA"}
    r = sim("exalted", existing=["LifeA"])
    assert r["added"] == pytest.approx({"ManaA": 1 / 6, "FireA": 2 / 6, "ColdA": 3 / 6})


def test_greater_exaltation_two_draws():
    r = sim("exalted", omens=["greater_exaltation"])
    assert total(r) == pytest.approx(1)
    assert all(len(ids) == 2 for _, ids in r["outcomes"])
    # life first 0.4, or after Mana / Fire / Cold
    want = 0.4 + 0.1 * 400 / 900 + 0.2 * 400 / 800 + 0.3 * 400 / 700
    assert craft_sim.target_chance(r, DATA, ["Life"]) == pytest.approx(want)


def test_chaos_and_whittling():
    r = sim("chaos", existing=["LifeA", "FireA"])
    assert total(r) == pytest.approx(1)
    assert r["removed"] == pytest.approx({"LifeA": 0.5, "FireA": 0.5})
    r = sim("chaos", existing=["LifeB", "FireA"], omens=["whittling"])
    assert r["removed"] == pytest.approx({"FireA": 1})
    # FireA removed first, so it can come back: pool minus Life group = 600
    assert r["added"]["FireA"] == pytest.approx(200 / 600)


def test_annulment_omens():
    r = sim("annulment", existing=["LifeA", "FireA"], omens=["dextral_annulment"])
    assert r["outcomes"] == [(1.0, ("LifeA",))]
    r = sim("annulment", existing=["LifeA", "ManaA", "FireA"], omens=["greater_annulment"])
    assert total(r) == pytest.approx(1)
    assert all(len(ids) == 1 for _, ids in r["outcomes"])


def test_magic_item_slots():
    r = sim("transmutation", rarity="normal")
    assert total(r) == pytest.approx(1)
    r = sim("augmentation", existing=["LifeA"], rarity="magic")
    assert set(r["added"]) == {"FireA", "ColdA"}  # the magic prefix slot is full


def test_errors():
    assert "needs a rare" in sim("exalted", rarity="magic")["error"]
    full = sim("augmentation", existing=["LifeA", "FireA"], rarity="magic")
    assert "no modifier can be added" in full["error"]
    with pytest.raises(ValueError):
        sim("chaos", omens=["sinistral_exaltation"])
    with pytest.raises(ValueError):
        sim("vaal")


def test_attempts():
    assert craft_sim.attempts(0) is None
    assert craft_sim.attempts(0.5) == {"mean": 2, "median": 1, "p90": 4}


async def test_handler(monkeypatch):
    from src import mcp_server

    monkeypatch.setattr(mcp_server, "_load_crafting_data", lambda _: DATA)
    monkeypatch.setattr(mcp_server, "_load_coe_weights", lambda _: COE)
    server = mcp_server.PoE2BuildOptimizerMCP.__new__(mcp_server.PoE2BuildOptimizerMCP)
    args = {"currency": "exalted", "base": "Test Ring", "ilvl": 83, "target": ["Life"]}
    text = (await server._handle_simulate_craft(args))[0].text
    assert "community estimate" in text and "**40.00%**" in text
    assert "median 2" in text and "## Assumptions" in text
    text = (await server._handle_simulate_craft({**args, "omens": ["whittling"]}))[0].text
    assert text.startswith("Error:") and "applies to chaos" in text


def test_tool_is_registered():
    source = (ROOT / "src" / "mcp_server.py").read_text(encoding="utf-8")
    assert 'name="simulate_craft"' in source and 'name == "simulate_craft"' in source
