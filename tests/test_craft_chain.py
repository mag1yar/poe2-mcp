"""craft_sim.simulate_chain: chains on the made-up pool of test_craft_sim, by hand."""

from __future__ import annotations

import pytest

from src import craft_sim
from tests.test_craft_sim import BASE, COE, DATA, sim


def chain(steps, existing=(), rarity="rare", **kw):
    steps = craft_sim.parse_steps(steps)
    return craft_sim.simulate_chain(DATA, COE, BASE, 83, list(existing), rarity, steps, **kw)


def chances(r, target):
    return [
        craft_sim.target_chance({"outcomes": s["outcomes"]}, DATA, [target]) for s in r["steps"]
    ]


def test_exalt_then_annul_by_hand():
    # exalt next to Fire: Life 400 / 800 = 1/2; annul keeps it with 1/2 -> 1/4
    r = chain(["exalted", "annulment"], existing=["FireA"])
    assert r["error"] is None
    assert chances(r, "Life") == pytest.approx([0.5, 0.25])
    assert sum(p for p, _ in r["steps"][-1]["outcomes"]) == pytest.approx(1)


def test_transmute_then_augment_changes_rarity():
    # Life first 0.4; a suffix first (0.5) leaves the prefix slot: Life 400 / 500
    r = chain(["transmutation", "augmentation"], rarity="normal")
    assert chances(r, "Life") == pytest.approx([0.4, 0.4 + 0.5 * 0.8])


def test_one_step_equals_simulate():
    cases = [
        ("exalted", ["FireA"], []),
        ("chaos", ["LifeB", "FireA"], ["whittling"]),
        ("exalted", [], ["greater_exaltation"]),
    ]
    for currency, existing, omens in cases:
        old = sim(currency, existing, omens=omens)
        r = chain([{"currency": currency, "omens": omens}], existing=existing)
        for target in ("Life", "Fire", "Cold"):
            assert chances(r, target)[0] == pytest.approx(
                craft_sim.target_chance(old, DATA, [target])
            )


def test_step_not_applicable_to_some_items_is_skipped():
    # annul removes one of three; only without Life or Mana can a prefix come back
    steps = ["annulment", {"currency": "exalted", "omens": ["sinistral_exaltation"]}]
    r = chain(steps, existing=["LifeA", "ManaA", "FireA"])
    assert r["steps"][1]["skipped"] == pytest.approx(1 / 3)
    assert "no modifier can be added" in r["steps"][1]["skip_reason"]
    assert chances(r, "Fire")[-1] == pytest.approx(2 / 3)


def test_errors_and_state_limit(monkeypatch):
    r = chain(["augmentation", "augmentation"], existing=["LifeA"], rarity="magic")
    assert "step 2 (augmentation) cannot be applied" in r["error"]
    r = chain(["exalted", "exalted"], max_states=1)
    assert "limit of 1" in r["error"]
    monkeypatch.setattr(craft_sim, "MAX_ITEMS", 3)  # one exalt gives 5 items
    assert "over 3 different items" in chain(["exalted"])["error"]
    with pytest.raises(ValueError):
        craft_sim.parse_steps([])
    with pytest.raises(ValueError):
        chain(["vaal"])


async def test_handlers_with_steps(monkeypatch):
    from tests.test_craft_profit import server_with

    server = server_with(monkeypatch)
    args = {
        "base": "Test Ring",
        "ilvl": 83,
        "existing_mods": ["FireA"],
        "target": ["Life"],
        "steps": [{"currency": "exalted"}, {"currency": "annulment"}],
    }
    text = (await server._handle_simulate_craft(args))[0].text
    assert "exalted -> annulment" in text and "| 1 | exalted | 4 | - | 50.00% |" in text
    assert "Chance after the chain: **25.00%**" in text
    # one attempt = exalt 1 + annul 2 = 3; mean 3 / 0.25 = 12
    prices = {"exalted": 1, "annulment": 2}
    text = (await server._handle_craft_profit({**args, "prices": prices}))[0].text
    assert "**Total: 3.00 exalted**" in text and "| mean | 4.0 | **12.00** |" in text
    steps = ["exalted", "exalted", "annulment"]
    text = (await server._handle_craft_profit({**args, "steps": steps, "prices": prices}))[0].text
    assert "Exalted Orb x2: 2.00" in text and "**Total: 4.00 exalted**" in text
    # without steps the old answer stays
    text = (await server._handle_simulate_craft({**args, "steps": None, "currency": "exalted"}))[
        0
    ].text
    assert "# Craft simulation: exalted" in text and "**50.00%**" in text


def test_typo_in_a_late_step_fails_at_once():
    with pytest.raises(ValueError, match="step 2: unknown currency 'regall'"):
        craft_sim.parse_steps(["transmutation", "regall"])
    with pytest.raises(ValueError, match="step 1: omen 'whittling'"):
        craft_sim.parse_steps([{"currency": "exalted", "omens": ["whittling"]}])


async def test_handler_review_fixes(monkeypatch):
    from tests.test_craft_profit import server_with

    server = server_with(monkeypatch)
    args = {"base": "Test Ring", "ilvl": 83, "target": ["Life"]}
    # over the limit: the computed steps are still shown
    monkeypatch.setattr(craft_sim, "MAX_STATES", 1)
    text = (await server._handle_simulate_craft({**args, "steps": ["exalted", "exalted"]}))[0].text
    assert "| 1 | exalted | 5 | - | 40.00% |" in text
    assert "**Cannot apply the rest of the chain:** after step 1" in text
    # greater_/perfect_ levels are from memory: the rule source says so
    monkeypatch.setattr(craft_sim, "MAX_STATES", 500)
    steps = {**args, "steps": ["greater_exalted"], "min_mod_level": 35}
    text = (await server._handle_simulate_craft(steps))[0].text
    assert "Rule source of greater_exalted:" in text and "NOT confirmed by data" in text
    assert "min_mod_level 35 applies to every step" in text
    # steps with currency / omens: refused, not silently ignored
    both = {**args, "steps": ["exalted"], "currency": "chaos"}
    for handler in (server._handle_simulate_craft, server._handle_craft_profit):
        assert "either currency/omens or steps" in (await handler(both))[0].text


CACHE_CHAIN = ["transmutation", "augmentation", "regal"]


def test_pool_cache_gives_the_same_chances(monkeypatch):
    cached = chain(CACHE_CHAIN, rarity="normal")
    real = craft_sim.Sim.candidates

    def uncached(self, *args):
        self._pools.clear()
        return real(self, *args)

    monkeypatch.setattr(craft_sim.Sim, "candidates", uncached)
    plain = chain(CACHE_CHAIN, rarity="normal")
    assert cached == plain  # exact, not approx: same pools in the same order


def test_pool_is_built_once_per_group_set(monkeypatch):
    builds, states = [], []
    real_pool, real_simulate = craft_sim.mod_pool, craft_sim.simulate
    monkeypatch.setattr(
        craft_sim, "mod_pool", lambda *a, **k: builds.append(1) or real_pool(*a, **k)
    )
    monkeypatch.setattr(
        craft_sim, "simulate", lambda *a, **k: states.append(1) or real_simulate(*a, **k)
    )
    assert chain(CACHE_CHAIN, rarity="normal")["error"] is None
    # states 1 + 5 + 6; LifeA and LifeB share a group: group sets 1 + 4 + 4
    assert (len(states), len(builds)) == (12, 9)


def test_pool_cache_key_has_rarity_and_slots():
    s = craft_sim.Sim(DATA, COE, BASE, 83)
    assert s.candidates(("LifeA",), "magic", [])[1] == {"PREFIX": 0, "SUFFIX": 1}
    assert s.candidates(("LifeA",), "rare", [])[1] == {"PREFIX": 2, "SUFFIX": 3}
    # mods without a mod id take slots but must not change the cached entry
    assert s.candidates(("LifeA",), "rare", ["SUFFIX"])[1] == {"PREFIX": 2, "SUFFIX": 2}
    assert s.candidates(("LifeA",), "rare", [])[1] == {"PREFIX": 2, "SUFFIX": 3}


def test_cached_pool_cannot_be_changed_by_a_caller():
    cands, _ = craft_sim.Sim(DATA, COE, BASE, 83).candidates((), "rare", [])
    assert isinstance(cands, tuple)
