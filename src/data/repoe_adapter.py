"""Pure converters: repoe-fork/poe2 dump -> the shapes of data/game/*.

Input is the parsed JSON of the published dump (https://repoe-fork.github.io/poe2/),
output keeps our existing field names and adds the fields crafting needs.
No I/O here; see scripts/fetch_repoe_data.py.

Fields the dump does not have (row_index, stat_key, per-level gem requirements)
are left out; a few PoB-only fields (gem_type, natural_max_level) are derived.
"""

import re
from typing import Any, Dict, List

# Int codes of the .datc64 columns, derived from the mod_ids shared between the
# dump 0.5.5.10 and our 0.5 r12 mods.json. Unknown names map to None; the string
# is always kept in domain_name / generation_type_name.
DOMAIN_CODES = {
    "item": 1,
    "flask": 2,
    "monster": 3,
    "chest": 4,
    "strongbox": 5,
    "area": 6,
    "sanctum_relic": 8,
    "crafted": 10,
    "misc": 11,
    "atlas": 12,
    "leaguestone": 13,
    "map_device": 15,
    "dummy": 16,
    "delve_area": 18,
    "synthesis_a": 19,
    "synthesis_globals": 20,
    "synthesis_bonus": 21,
    "affliction_jewel": 22,
    "heist_area": 23,
    "heist_npc": 24,
    "heist_trinket": 25,
    "veiled": 27,
    "desecrated": 28,
    "expedition_relic": 29,
    "sentinel": 31,
    "memory_line": 32,
    "tablet": 34,
    "ultimatum_key": 35,
    "vault_key": 36,
    "incursion_limb": 37,
}
GENERATION_TYPE_CODES = {
    "prefix": 1,
    "suffix": 2,
    "unique": 3,
    "nemesis": 4,
    "corrupted": 5,
    "bloodlines": 6,
    "torment": 7,
    "tempest": 8,
    "talisman": 9,
    "essence": 11,
    "bestiary": 13,
    "delve_area": 14,
    "synthesis_a": 15,
    "synthesis_globals": 16,
    "synthesis_bonus": 17,
    "blight": 18,
    "monster_affliction": 20,
    "expedition_logbook": 23,
    "scourge_gimmick": 26,
    "instilled": 33,
    "azmeri_empowered_monster": 34,
}

# 0.5 r12 calls code 3 IMPLICIT and the server's generation_type filter expects it.
GENERATION_TYPE_NAMES = {"unique": "IMPLICIT"}

_CRAFTING_MOD_FIELDS = (
    "type",
    "groups",
    "spawn_weights",  # ordered: the first tag the item has decides
    "generation_weights",
    "implicit_tags",
    "adds_tags",
    "is_essence_only",
    "grants_effects",
    "grants_skill_gems",
    "text",
)


def convert_mods(mods: Dict[str, Any]) -> List[Dict[str, Any]]:
    out = []
    for mod_id, mod in mods.items():
        domain = mod.get("domain")
        generation = mod.get("generation_type") or ""
        stats = [
            {
                "stat_id": s["id"],
                "min_value": s["min"],
                "max_value": s["max"],
                "is_empty": False,
            }
            for s in mod.get("stats", [])
        ]
        entry = {
            "mod_id": mod_id,
            "display_name": mod.get("name", ""),
            "level_requirement": mod.get("required_level", 0),
            "domain": DOMAIN_CODES.get(domain),
            "domain_name": domain,
            "generation_type": GENERATION_TYPE_CODES.get(generation),
            "generation_type_name": GENERATION_TYPE_NAMES.get(generation, generation.upper()),
            "stats": stats,
            "active_stat_count": len(stats),
        }
        entry.update({k: mod[k] for k in _CRAFTING_MOD_FIELDS if k in mod})
        out.append(entry)
    return out


def spawn_tags_from_mods(mods: Dict[str, Any]) -> Dict[str, List[str]]:
    """mod_id -> tags that allow the mod when they are the only tag asked about.

    A flat list cannot keep the game's rule "the first tag of spawn_weights the
    item has decides": [gloves:0, str_armour:1] forbids str_armour gloves, yet
    str_armour is listed. Good for a one-tag query (get_available_mods asks one
    item class); for a real base use spawn_weight() on mods.json.
    """
    out = {}
    for mod_id, mod in mods.items():
        tags = [w["tag"] for w in mod.get("spawn_weights", []) if w["weight"] > 0]
        if tags:
            out[mod_id] = tags
    return out


def spawn_weight(spawn_weights: List[Dict[str, Any]], item_tags) -> int:
    """Weight of a mod on an item with `item_tags`: the first listed tag it has decides."""
    tags = set(item_tags)
    return next((w["weight"] for w in spawn_weights if w["tag"] in tags), 0)


def convert_base_items(
    base_items: Dict[str, Any], item_classes: Dict[str, Any]
) -> Dict[str, Dict[str, Any]]:
    out = {}
    for item_id, item in base_items.items():
        if item.get("name", "").startswith("[DNT]"):  # internal rows, as in 0.5 r12
            continue
        item_class = item.get("item_class", "")
        entry = {
            "id": item_id,
            "name": item.get("name") or item_id,  # as in 0.5 r12
            "item_class": item_class,
            "item_class_name": item_classes.get(item_class, {}).get("name", ""),
        }
        for key in ("domain", "tags", "drop_level", "implicits", "release_state"):
            if key in item:
                entry[key] = item[key]
        out[item_id] = entry
    return out


def _gems_by_effect(skill_gems: Dict[str, Any]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for gem in skill_gems.values():
        for effect_id in gem.get("grants_skills") or []:
            out.setdefault(effect_id, gem)
    return out


def _static_stats(skill: Dict[str, Any]) -> Dict[str, Any]:
    """stat_id -> value; flags without a value become True."""
    return {
        s["id"]: s.get("value", True)
        for stat_set in skill.get("stat_sets", [])
        for s in stat_set.get("static", {}).get("stats", [])
        if s.get("id")
    }


def name_from_effect_id(effect_id: str) -> str:
    """SupportTempestuousTempoPlayer -> Tempestuous Tempo (0.5 r12 still had a gem for it)."""
    core = re.sub(r"^Support|Player(?=[A-Z]|$)", "", effect_id)
    return re.sub(r"(?<=[a-z])(?=[A-Z])", " ", core).strip() or effect_id


def _requirements(gem: Dict[str, Any]) -> Dict[str, int]:
    weights = gem.get("requirement_weights", {})
    return {
        "str": weights.get("strength", 0),
        "dex": weights.get("dexterity", 0),
        "int": weights.get("intelligence", 0),
    }


def convert_support_gems(
    skills: Dict[str, Any], skill_gems: Dict[str, Any]
) -> Dict[str, Dict[str, Any]]:
    """Support effects: the records of skills.json that have `support_gem`."""
    gems = _gems_by_effect(skill_gems)
    out = {}
    for effect_id, skill in skills.items():
        support = skill.get("support_gem")
        if support is None:
            continue
        gem = gems.get(effect_id, {})
        # Effects without a gem item (monster/unused/removed variants) get a name from the id.
        name = gem.get("base_item", {}).get("display_name") or name_from_effect_id(effect_id)
        out[effect_id] = {
            "id": effect_id,
            "name": f"{name} Support",  # as in 0.5 r12
            "is_support": True,
            "has_gem_item": bool(gem),
            "tier": gem.get("crafting_level"),
            "requirements": _requirements(gem),
            "effects": _static_stats(skill),
            "tags": gem.get("tags", []),
            # Same placeholder as 0.5 r12: gem_synergy_calculator matches these
            # against lowercase spell tags. The real rules are the *_types below.
            "compatible_with": ["spell", "attack"],
            "max_level": len(skill.get("per_level", {})),
            "allowed_types": support.get("allowed_types", []),
            "excluded_types": support.get("excluded_types", []),
            "added_types": support.get("added_types", []),
            "supports_gems_only": support.get("supports_gems_only", False),
        }
    return out


def _spirit(skill: Dict[str, Any]) -> Any:
    levels = skill.get("per_level", {})
    for block in [skill.get("static", {})] + [levels[k] for k in sorted(levels, key=int)]:
        spirit = block.get("reservations", {}).get("spirit")
        if spirit is not None:
            return spirit
    return None


# (gem tag or skill type, PoB2 category), first match wins. Checked against the
# 0.5 r12 PoB2 categories by gem name: 924 of 958 equal. Every PoB2 Spell but
# Convalescence stays a Spell (list_all_spells filters on it); 6 PoB2 Buffs and
# 1 Support become Spell.
_CATEGORY_RULES = (
    ("warcry", "Warcry"),
    ("mark", "Mark"),
    ("banner", "Banner"),
    ("Spell", "Spell"),
    ("minion", "Minion"),
    ("persistent", "Buff"),
    ("buff", "Buff"),
    ("Meta", "Meta"),
    ("Attack", "Attack"),
    ("Channel", "Channelling"),
)


def _gem_category(gem: Dict[str, Any], skill_types: List[str]) -> str:
    """PoB2-style gem_type (Spell/Attack/Buff/...) that the readers filter on."""
    kind = gem.get("gem_type", "")
    if kind == "support":
        return "Support"
    marks = set(gem.get("tags", [])) | set(skill_types)
    return next((cat for mark, cat in _CATEGORY_RULES if mark in marks), kind.capitalize())


def _levels(skill: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """per_level (+ static) in the 0.5 r12 level shape: cost, cooldown, spirit."""
    static = skill.get("static", {})
    out = {}
    for key, block in (skill.get("per_level") or {"1": {}}).items():
        merged = {**static, **block}
        entry: Dict[str, Any] = {}
        costs = merged.get("costs") or {}
        if costs:
            cost_type, value = next(iter(costs.items()))
            entry["cost"] = {"type": cost_type, "value": value}
        if merged.get("cooldown"):
            entry["cooldown"] = merged["cooldown"] / 1000
        spirit = (merged.get("reservations") or {}).get("spirit")
        if spirit is not None:
            entry["spirit_reservation_flat"] = spirit
        out[key] = entry
    return out


def convert_skill_gems(skill_gems: Dict[str, Any], skills: Dict[str, Any]) -> List[Dict[str, Any]]:
    out = []
    for gem_id, gem in skill_gems.items():
        base = gem.get("base_item", {})
        if base.get("display_name", "").startswith("[DNT"):  # internal rows, absent in 0.5 r12
            continue
        effect_id = (gem.get("grants_skills") or [None])[0]
        skill = skills.get(effect_id, {})
        active = skill.get("active_skill", {})
        cast_time = skill.get("cast_time")
        gem_id = base.get("id", gem_id)
        per_level = skill.get("per_level") or {}
        stat_set_ids = [ss.get("id") for ss in skill.get("stat_sets", []) if ss.get("id")]
        out.append(
            {
                "gem_id": gem_id,
                "variant_id": re.sub(
                    r"^(Unique)?(Skill|Support)Gem", "", gem_id.rsplit("/", 1)[-1]
                ),
                "name": base.get("display_name", ""),
                "base_type_name": base.get("display_name", ""),
                "gem_kind": gem.get("gem_type", ""),  # the dump's own: active/support/spirit
                "gem_type": _gem_category(gem, active.get("types", [])),
                "tier": gem.get("crafting_level"),
                # ponytail: the dump has no max level. Checked on 0.5.5.10 against r12: 40 rows
                # -> 20 for all 401 active gems r12 calls 20 (r12 says 1 for Unleash and
                # Detonate Minion); shorter tables (Parry, Raise Shield, Cast on X) -> 1.
                "natural_max_level": (20 if len(per_level) >= 20 else 1) if per_level else None,
                "requirements": _requirements(gem),
                "weapon_requirements": active.get("weapon_restrictions") or None,
                "tags": gem.get("tags", []),
                "tag_string": ", ".join(
                    t for t in gem.get("tags", []) if t != "grants_active_skill"
                ),
                "additional_stat_sets": stat_set_ids[1:],
                "release_state": base.get("release_state"),
                "grants_skills": gem.get("grants_skills", []),
                "granted_effect": (
                    {
                        "effect_id": effect_id,
                        "skill_types": active.get("types", []),
                        "cast_time": cast_time / 1000 if cast_time else None,
                        "spirit_reservation": _spirit(skill),
                        "levels": _levels(skill),
                        "stat_sets": [],
                    }
                    if skill
                    else None
                ),
            }
        )
    return out


def stat_ids(mods: Dict[str, Any], stats_by_file: Dict[str, Any]) -> List[str]:
    """All stat ids the dump mentions. The dump has no Stats table row indices."""
    ids = {s["id"] for mod in mods.values() for s in mod.get("stats", [])}
    ids.update(
        token["stat"]
        for entry in stats_by_file.values()
        for token in entry.get("tokens", [])
        if token.get("stat")
    )
    return sorted(ids)
