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
            rule[key] = value
            if key in OMEN_ASSUMPTIONS:
                notes.append(OMEN_ASSUMPTIONS[key])
    return rule, notes


class Sim:
    """Pool lookups for one base / ilvl; weights from CoE."""

    def __init__(self, data, coe, base, ilvl: int, unmatched: Dict[str, int] = None):
        self.data, self.coe, self.base, self.ilvl = data, coe, base, ilvl
        self.unmatched = unmatched or {}  # kind -> mods on the item with no mod id
        self.missing: set = set()

    def candidates(self, ids: Tuple[str, ...], rarity: str):
        """[(mod, weight)] that can roll next to ids, and free slots {kind: n}."""
        r = mod_pool(self.data, self.base, self.ilvl, list(ids), rarity=rarity)
        mods = [m for kind in KINDS for grp in r["pool"][kind].values() for m in grp]
        ch = pool_chances(mods, self.coe, self.base["name"])
        if ch is None:
            raise ValueError(f"no Craft of Exile weights for base '{self.base['name']}'")
        self.missing.update(ch["missing"])
        free = dict(zip(KINDS, r["free"] or (0, 0)))
        for kind in KINDS:
            free[kind] = max(free[kind] - self.unmatched.get(kind, 0), 0)
        return [(m, ch["weights"][m["mod_id"]]) for m in mods if m["mod_id"] in ch["weights"]], free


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
        g = set(_groups(m))
        rest = [(x, v) for x, v in cands if not g & set(_groups(x))]
        f2 = dict(free)
        f2[m["generation_type_name"]] -= 1
        _add(rest, f2, n - 1, rule, tags, ids + (m["mod_id"],), p * w / total, out)


def _removals(data, ids, rule) -> List[Tuple[float, Tuple[str, ...]]]:
    """[(p, removed ids)] for the removal step."""
    n = rule.get("remove", 0)
    if not n:
        return [(1.0, ())]
    mods = [data["mods"][i] for i in ids]
    kind = rule.get("remove_kind")
    pick = [m for m in mods if kind is None or m.get("generation_type_name") == kind]
    if rule.get("remove_lowest") and pick:
        low = min(m.get("level_requirement", 0) for m in pick)
        pick = [m for m in pick if m.get("level_requirement", 0) == low]
    if not pick:
        return []
    n = min(n, len(pick))
    share = 1 / math.comb(len(pick), n)
    return [(share, combo) for combo in combinations([m["mod_id"] for m in pick], n)]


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
    unmatched: Optional[Dict[str, int]] = None,
) -> Dict[str, Any]:
    """Exact outcomes of one action.

    Returns {"outcomes": [(p, final ids)], "added": {mod_id: p}, "removed":
    {mod_id: p}, "missing_weights": [mod_id], "assumptions": [str], "rule": rule,
    "error": str | None}. Probabilities of outcomes sum to 1 (when no error).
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
        "rule": rule,
        "error": None,
    }
    if rarity not in rule["requires"]:
        result["error"] = (
            f"{currency} needs a {' or '.join(rule['requires'])} item, this one is {rarity}"
        )
        return result
    ids = tuple(dict.fromkeys(i for i in existing if i in data["mods"]))
    sim = Sim(data, coe, base, ilvl, unmatched)
    after = rule.get("result", rarity)
    tags = None
    if rule.get("homogenise"):
        tags = {t for i in ids for t in data["mods"][i].get("implicit_tags") or ()}

    removals = _removals(data, ids, rule)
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
        cands, free = sim.candidates(left, after)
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
        if any(matches(data["mods"][i], targets, min_level) for i in final)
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
