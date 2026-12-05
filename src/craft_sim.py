"""Craft simulator: exact outcome distribution of one currency use (+ omens).

Model (Craft of Exile style): the pool is mod_data.mod_pool (base spawn tags,
ilvl, free groups, free slots); a new mod is picked from the prefixes and
suffixes together with chance weight / sum of weights (CoE community weights);
a removed mod is picked uniformly. One action is enumerated exactly; repeated
attempts assume the same starting item each time (geometric distribution).

Currencies and omens are data (the tables below), not branches: after a patch
edit the tables. Each entry says where its rule comes from.
"""

from __future__ import annotations

import math
from itertools import combinations
from typing import Any, Dict, Iterable, List, Optional, Tuple

try:
    from .mod_data import mod_pool, pool_chances
except ImportError:
    from src.mod_data import mod_pool, pool_chances

KINDS = ("PREFIX", "SUFFIX")
DUMP = "item description in the repoe-fork dump 0.5.5.10"
MEMORY = "general knowledge, NOT confirmed by data"

# requires: item rarity before; result: rarity after; remove/add: mod counts;
# min_level: minimum modifier level of added mods (Greater/Perfect).
_BASIC = {
    "transmutation": {"requires": ("normal",), "result": "magic", "add": 1},
    "augmentation": {"requires": ("magic",), "result": "magic", "add": 1},
    "regal": {"requires": ("magic",), "result": "rare", "add": 1},
    "exalted": {"requires": ("rare",), "result": "rare", "add": 1},
    "chaos": {"requires": ("rare",), "result": "rare", "remove": 1, "add": 1},
}
# ponytail: tier levels are from memory (0.3+ values); the min_mod_level argument overrides
_TIERS = {
    "transmutation": (55, 70),
    "augmentation": (55, 70),
    "regal": (35, 50),
    "exalted": (35, 50),
    "chaos": (35, 50),
}
CURRENCIES: Dict[str, Dict[str, Any]] = {
    "annulment": {
        "requires": ("magic", "rare"),
        "remove": 1,
        "source": DUMP,
    },
}
for _name, _rule in _BASIC.items():
    CURRENCIES[_name] = {**_rule, "min_level": 0, "source": DUMP}
    for _tier, _lvl in zip(("greater", "perfect"), _TIERS[_name]):
        CURRENCIES[f"{_tier}_{_name}"] = {
            **_rule,
            "min_level": _lvl,
            "source": DUMP + f"; minimum modifier level {_lvl}: " + MEMORY,
        }

# applies: base currency names (tiers included); the other keys override the rule.
OMENS: Dict[str, Dict[str, Any]] = {
    "sinistral_exaltation": {"applies": ("exalted",), "add_kind": "PREFIX"},
    "dextral_exaltation": {"applies": ("exalted",), "add_kind": "SUFFIX"},
    "greater_exaltation": {"applies": ("exalted",), "add": 2},
    "homogenising_exaltation": {"applies": ("exalted",), "homogenise": True},
    "sinistral_coronation": {"applies": ("regal",), "add_kind": "PREFIX"},
    "dextral_coronation": {"applies": ("regal",), "add_kind": "SUFFIX"},
    "homogenising_coronation": {"applies": ("regal",), "homogenise": True},
    "sinistral_annulment": {"applies": ("annulment",), "remove_kind": "PREFIX"},
    "dextral_annulment": {"applies": ("annulment",), "remove_kind": "SUFFIX"},
    "greater_annulment": {"applies": ("annulment",), "remove": 2},
    "sinistral_erasure": {"applies": ("chaos",), "remove_kind": "PREFIX"},
    "dextral_erasure": {"applies": ("chaos",), "remove_kind": "SUFFIX"},
    "whittling": {"applies": ("chaos",), "remove_lowest": True},
}

ASSUMPTIONS = [
    "A new mod is drawn from prefixes and suffixes together, chance = CoE weight / sum "
    "of weights of every mod that can roll (CoE model, not confirmed by the game).",
    "Mods without a CoE weight are left out of the pool, so real chances of the others "
    "are somewhat lower.",
    "A removed mod is picked uniformly among the removable ones.",
    "Chaos removes first, then adds; the removed mod can come back.",
    "Attempts: every attempt starts from this same item (e.g. a fresh base each time); "
    "the cost of restoring it is not counted.",
]
OMEN_ASSUMPTIONS = {
    "homogenise": "Homogenising: 'same type' is read as sharing a mod tag (implicit_tags) "
    "with a mod already on the item; the game text does not define it.",
    "remove_lowest": "Whittling: lowest = lowest required level; ties are picked uniformly.",
    "add": "Greater Exaltation: the second mod is drawn after the first one (its group and "
    "slot are taken); if no slot is left, only one mod is added.",
}


def _groups(mod: Dict[str, Any]) -> List[str]:
    return mod.get("groups") or ["id:" + mod["mod_id"]]


def build_rule(currency: str, omens: Iterable[str] = ()) -> Tuple[Dict[str, Any], List[str]]:
    """Currency rule with omens applied, plus omen-specific assumptions. ValueError on misuse."""
    if currency not in CURRENCIES:
        raise ValueError(f"unknown currency '{currency}'; known: {', '.join(sorted(CURRENCIES))}")
    rule = dict(CURRENCIES[currency])
    family = currency.split("_")[-1]
    notes: List[str] = []
    set_by: Dict[str, str] = {}
    for omen in omens:
        spec = OMENS.get(omen)
        if spec is None:
            raise ValueError(f"unknown omen '{omen}'; known: {', '.join(sorted(OMENS))}")
        if family not in spec["applies"]:
            raise ValueError(
                f"omen '{omen}' applies to {', '.join(spec['applies'])}, not {currency}"
            )
        for key, value in spec.items():
            if key == "applies":
                continue
            if key in set_by and rule[key] != value:
                raise ValueError(f"omens '{set_by[key]}' and '{omen}' contradict each other")
            set_by[key] = omen
            rule[key] = value
            if key in OMEN_ASSUMPTIONS:
                notes.append(OMEN_ASSUMPTIONS[key])
        notes.append(f"Omen {omen}: rule from the {DUMP}")
    return rule, notes


class Sim:
    """Pool lookups for one base / ilvl; weights from CoE. data and coe must not change."""

    def __init__(self, data, coe, base, ilvl: int):
        self.data, self.coe, self.base, self.ilvl = data, coe, base, ilvl
        self.missing: set = set()
        # (taken groups, prefixes, suffixes, rarity) -> pool; everything else
        # mod_pool and pool_chances read is fixed for this instance
        self._pools: Dict[Tuple, Tuple] = {}

    def candidates(self, ids: Tuple[str, ...], rarity: str, anon_kinds: List[str]):
        """((mod, weight), ...) that can roll next to ids, and free slots {kind: n}.

        anon_kinds: kinds of the mods on the item that have no mod id (take a slot)."""
        mods = [self.data["mods"][i] for i in ids]
        kinds = [m.get("generation_type_name") for m in mods]
        key = (
            frozenset(g for m in mods for g in _groups(m)),
            *(kinds.count(k) for k in KINDS),
            rarity,
        )
        hit = self._pools.get(key)
        if hit is None:
            hit = self._pools[key] = self._build_pool(ids, rarity)
        cands, slots, missing = hit
        self.missing.update(missing)
        free = {k: max(n - anon_kinds.count(k), 0) for k, n in zip(KINDS, slots)}
        return cands, free

    def _build_pool(self, ids: Tuple[str, ...], rarity: str):
        r = mod_pool(self.data, self.base, self.ilvl, list(ids), rarity=rarity)
        if r["free"] is None:
            raise ValueError(
                f"affix limits of a {rarity} {self.base['name']} are not modelled "
                "(rare jewels, flasks, charms)"
            )
        mods = [m for kind in KINDS for grp in r["pool"][kind].values() for m in grp]
        ch = pool_chances(mods, self.coe, self.base["name"])
        if ch is None:
            raise ValueError(f"no Craft of Exile weights for base '{self.base['name']}'")
        weights = ch["weights"]
        # a tuple: it is cached, a caller must not be able to change it
        cands = tuple((m, weights[m["mod_id"]]) for m in mods if m["mod_id"] in weights)
        return cands, r["free"], ch["missing"]


def _add(cands, free, n, rule, tags, ids, p, out):
    """Enumerate n sequential weighted draws; append (p, ids) leaves to out."""
    kind_only = rule.get("add_kind")
    pool = [
        (m, w)
        for m, w in cands
        if free[m["generation_type_name"]] > 0
        and (kind_only is None or m["generation_type_name"] == kind_only)
        and m.get("level_requirement", 0) >= rule.get("min_level", 0)
        and (tags is None or tags & set(m.get("implicit_tags") or ()))
        and w > 0
    ]
    total = sum(w for _, w in pool)
    if n == 0 or total == 0:
        out.append((p, ids))
        return
    for m, w in pool:
        if n == 1:  # last draw: no need to narrow the pool
            out.append((p * w / total, ids + (m["mod_id"],)))
            continue
        g = set(_groups(m))
        rest = [(x, v) for x, v in cands if not g & set(_groups(x))]
        f2 = dict(free)
        f2[m["generation_type_name"]] -= 1
        _add(rest, f2, n - 1, rule, tags, ids + (m["mod_id"],), p * w / total, out)


def _removals(data, ids, anon, rule) -> List[Tuple[float, Tuple[str, ...]]]:
    """[(p, removed ids)] for the removal step; anon: {id: kind} of mods without mod id."""
    n = rule.get("remove", 0)
    if not n:
        return [(1.0, ())]

    def kind_of(i):
        return anon[i] if i in anon else data["mods"][i].get("generation_type_name")

    kind = rule.get("remove_kind")
    pick = [i for i in ids if kind is None or kind_of(i) == kind]
    if rule.get("remove_lowest") and pick:  # anon mods are refused before this

        def level(i):
            return data["mods"][i].get("level_requirement", 0)

        low = min(level(i) for i in pick)
        pick = [i for i in pick if level(i) == low]
    if not pick:
        return []
    n = min(n, len(pick))
    share = 1 / math.comb(len(pick), n)
    return [(share, combo) for combo in combinations(pick, n)]


def simulate(
    data: Dict[str, Any],
    coe: Optional[Dict[str, Any]],
    base: Dict[str, Any],
    ilvl: int,
    existing: List[str],
    rarity: str,
    currency: str,
    omens: Iterable[str] = (),
    min_mod_level: Optional[int] = None,
    unmatched: Optional[List[Optional[str]]] = None,
    sim: Optional[Sim] = None,
) -> Dict[str, Any]:
    """Exact outcomes of one action.

    Returns {"outcomes": [(p, final ids)], "added": {mod_id: p}, "removed":
    {mod_id: p}, "missing_weights": [mod_id], "assumptions": [str], "unconfirmed":
    [str], "rule": rule, "error": str | None}. Probabilities of outcomes sum to 1
    (when no error). unmatched: kind ("PREFIX" / "SUFFIX" / None if not known) of
    each mod on the item that has no mod id; they appear as "?prefix#1"-like ids.
    sim: pool cache to reuse; it must be built from the same data, coe, base, ilvl.
    """
    rule, notes = build_rule(currency, omens)
    if min_mod_level is not None:
        rule["min_level"] = min_mod_level
    result = {
        "outcomes": [],
        "added": {},
        "removed": {},
        "missing_weights": [],
        "assumptions": ASSUMPTIONS + notes,
        "unconfirmed": [],
        "rule": rule,
        "error": None,
    }
    if rarity not in rule["requires"]:
        result["error"] = (
            f"{currency} needs a {' or '.join(rule['requires'])} item, this one is {rarity}"
        )
        return result
    unknown = [i for i in existing if i not in data["mods"]]
    if unknown:
        result["error"] = f"unknown mod ids {unknown}: their slots and groups cannot be counted"
        return result
    anon = {f"?{(k or 'unknown').lower()}#{n}": k for n, k in enumerate(unmatched or [], 1)}
    if anon:
        if None in anon.values() and (
            rule.get("add") or rule.get("remove_kind") or rule.get("remove_lowest")
        ):
            result["error"] = (
                f"{list(anon.values()).count(None)} mods on the item are not matched and not "
                "marked prefix/suffix (plain Ctrl+C): copy the item with Ctrl+Alt+C or pass "
                "existing_mods"
            )
            return result
        if rule.get("remove_lowest"):
            result["error"] = "Whittling needs every mod's level; some mods have no mod id"
            return result
        result["unconfirmed"].append(
            f"{len(anon)} mods on the item have no mod id: their groups are unknown, so a mod "
            "of the same group may be counted as possible (Ctrl+Alt+C matches more mods)"
        )
    ids = tuple(dict.fromkeys(existing)) + tuple(anon)
    sim = sim or Sim(data, coe, base, ilvl)
    sim.missing = set()  # per call
    after = rule.get("result", rarity)
    tags = None
    if rule.get("homogenise"):
        tags = {t for i in ids if i not in anon for t in data["mods"][i].get("implicit_tags") or ()}

    removals = _removals(data, ids, anon, rule)
    if not removals:
        result["error"] = "no modifier of the required kind to remove"
        return result
    for p_rm, removed in removals:
        left = tuple(i for i in ids if i not in removed)
        for i in removed:
            result["removed"][i] = result["removed"].get(i, 0) + p_rm
        if not rule.get("add"):
            result["outcomes"].append((p_rm, left))
            continue
        known = tuple(i for i in left if i not in anon)
        cands, free = sim.candidates(known, after, [anon[i] for i in left if i in anon])
        leaves: List[Tuple[float, Tuple[str, ...]]] = []
        _add(cands, free, rule["add"], rule, tags, left, p_rm, leaves)
        if len(leaves) == 1 and leaves[0][1] == left and not removed:
            result["error"] = "no modifier can be added (no free slot of that kind or empty pool)"
            return result
        result["outcomes"].extend(leaves)
        for p, final in leaves:
            for i in final[len(left) :]:
                result["added"][i] = result["added"].get(i, 0) + p

    result["missing_weights"] = sorted(sim.missing)
    return result


def matches(mod: Dict[str, Any], targets: List[str], min_level: int = 0) -> bool:
    """mod_id, group or a case-insensitive piece of the mod text/id."""
    if mod.get("level_requirement", 0) < min_level:
        return False
    hay = " ".join([mod["mod_id"], mod.get("text") or "", *(mod.get("groups") or [])]).lower()
    return any(t.lower() in hay for t in targets)


def target_chance(result, data, targets: List[str], min_level: int = 0) -> float:
    """P(the item after the action has a mod matching targets)."""
    return sum(
        p
        for p, final in result["outcomes"]
        if any(i in data["mods"] and matches(data["mods"][i], targets, min_level) for i in final)
    )


def attempts(p: float) -> Optional[Dict[str, float]]:
    """Geometric distribution of tries until the first success."""
    if p <= 0:
        return None
    if p >= 1:
        return {"mean": 1, "median": 1, "p90": 1}

    def q(level):
        return math.ceil(math.log(1 - level) / math.log(1 - p))

    return {"mean": 1 / p, "median": q(0.5), "p90": q(0.9)}


# ponytail: a chain is enumerated exactly, one simulate() per reachable item state;
# above this many states it is refused. The limit does NOT guarantee the time of a step.
# Measured on a live ring with the pool cache: 0.7-5.5 ms per state in the chains tried
# (about 10 s at the limit), but ~30 ms when nearly every state has a new group set
# (~60 s at the limit): a pool build costs that much, mod_pool sorts every mod.
# Upgrade path: build the pool once and filter it by taken groups.
MAX_STATES = 2000
MAX_ITEMS = 200_000  # distinct items after the last step (memory)


def parse_steps(raw: Any) -> List[Tuple[str, List[str]]]:
    """[{"currency": "exalted", "omens": [...]} or "exalted", ...] -> [(currency, omens)]."""
    steps = []
    for step in [raw] if isinstance(raw, (str, dict)) else list(raw or []):
        if isinstance(step, str):
            step = {"currency": step}
        if not isinstance(step, dict):
            raise ValueError(f"a step is a currency name or {{currency, omens}}, got {step!r}")
        omens = step.get("omens") or []
        omens = [omens] if isinstance(omens, str) else omens
        steps.append(
            (
                str(step.get("currency") or "").strip().lower(),
                [o.strip().lower().removeprefix("omen_of_") for o in omens],
            )
        )
    if not steps:
        raise ValueError("steps is empty")
    for n, (currency, omens) in enumerate(steps, 1):  # a typo fails now, not at its step
        try:
            build_rule(currency, omens)
        except ValueError as e:
            raise ValueError(f"step {n}: {e}") from None
    return steps


def _anon_kind(anon_id: str) -> Optional[str]:
    kind = anon_id[1:].split("#")[0].upper()  # "?prefix#1" -> PREFIX
    return kind if kind in KINDS else None


def simulate_chain(
    data: Dict[str, Any],
    coe: Optional[Dict[str, Any]],
    base: Dict[str, Any],
    ilvl: int,
    existing: List[str],
    rarity: str,
    steps: List[Tuple[str, List[str]]],
    min_mod_level: Optional[int] = None,
    unmatched: Optional[List[Optional[str]]] = None,
    max_states: Optional[int] = None,
) -> Dict[str, Any]:
    """Exact item distribution after each step of a chain (simulate() on every state).

    Returns {"steps": [{"currency", "omens", "outcomes": [(p, mod ids)], "states": n,
    "skipped": p, "skip_reason": str | None}], "assumptions", "unconfirmed",
    "missing_weights", "error"}. A step that cannot be applied to a reachable item
    (e.g. no free slot) leaves that item as it is and counts it as skipped; a step that
    applies to none is an error, as is going over max_states.
    """
    out: Dict[str, Any] = {
        "steps": [],
        "assumptions": [],
        "unconfirmed": [],
        "missing_weights": [],
        "error": None,
    }
    missing: set = set()
    sim = Sim(data, coe, base, ilvl)
    max_states = MAX_STATES if max_states is None else max_states
    states = {(tuple(dict.fromkeys(existing)), tuple(unmatched or ()), rarity): 1.0}
    for n, (currency, omens) in enumerate(steps, 1):
        source = f"Rule source of {currency}: {build_rule(currency, omens)[0]['source']}"
        if source not in out["assumptions"]:
            out["assumptions"].append(source)
        if n > 1 and len(states) > max_states:
            out["error"] = (
                f"after step {n - 1} the item can be in {len(states)} different states, over "
                f"the limit of {max_states} for an exact calculation: shorten the chain or "
                "use omens that narrow it"
            )
            return out
        nxt: Dict[Tuple, float] = {}
        skipped, reason = 0.0, None
        for (ids, anon, rar), p in states.items():
            r = simulate(
                data,
                coe,
                base,
                ilvl,
                list(ids),
                rar,
                currency,
                omens,
                min_mod_level,
                list(anon),
                sim=sim,
            )
            if r["error"]:
                skipped += p
                reason = reason or r["error"]
                nxt[(ids, anon, rar)] = nxt.get((ids, anon, rar), 0) + p
                continue
            after = r["rule"].get("result", rar)
            for q, final in r["outcomes"]:
                known = tuple(sorted(i for i in final if not i.startswith("?")))
                kinds = tuple(sorted((_anon_kind(i) for i in final if i.startswith("?")), key=str))
                key = (known, kinds, after)
                nxt[key] = nxt.get(key, 0) + p * q
            if len(nxt) > MAX_ITEMS:
                out["error"] = (
                    f"step {n} ({currency}) gives over {MAX_ITEMS} different items, too many "
                    "for an exact calculation: shorten the chain or use omens that narrow it"
                )
                return out
            for field in ("assumptions", "unconfirmed"):
                out[field] += [a for a in r[field] if a not in out[field]]
            missing.update(r["missing_weights"])
        if skipped > 1 - 1e-9:
            out["error"] = f"step {n} ({currency}) cannot be applied: {reason}"
            return out
        states = nxt
        out["steps"].append(
            {
                "currency": currency,
                "omens": list(omens),
                "outcomes": [(p, ids) for (ids, _, _), p in states.items()],
                "states": len(states),
                "skipped": skipped,
                "skip_reason": reason,
            }
        )
    out["missing_weights"] = sorted(missing)
    return out
