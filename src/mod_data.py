"""
Mod-data helpers for MCP handlers.

Lives in its own light-weight module (no heavy imports) so unit tests can
exercise the stat-resolution logic without pulling in mcp_server or
SQLAlchemy. Closes the #118 inline-stat_id audit gap.

The contract: every mod record in data/game/mods/mods.json (and the
identical legacy copy at data/poe2_mods_extracted.json) carries a `stats`
list. Each non-empty entry has a resolved `stat_id` string inline as of
data-v0.5.0-r5. Consumers MUST prefer the inline field; cross-reference
through data/game/stats/ is only a fallback for older extractions.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from .data.repoe_adapter import DOMAIN_CODES, spawn_weight

logger = logging.getLogger(__name__)


def resolve_stat_id(
    stat_entry: Dict[str, Any],
    stat_lookup: Optional[Dict[int, str]] = None,
) -> Optional[str]:
    """Return the stat_id for a single mod stat entry, or None when empty.

    Order of preference:
      1. Inline `stat_id` field (post data-v0.5.0-r5).
      2. Cross-reference `stat_lookup[stat_key]` (legacy fallback).
      3. None.

    Returns None for entries marked `is_empty=True` regardless of source.
    """
    if not stat_entry or stat_entry.get("is_empty"):
        return None
    inline = stat_entry.get("stat_id")
    if inline:
        return inline
    if stat_lookup is not None:
        sk = stat_entry.get("stat_key")
        if sk is not None and sk in stat_lookup:
            return stat_lookup[sk]
    return None


def iter_resolved_stats(
    mod: Dict[str, Any],
    stat_lookup: Optional[Dict[int, str]] = None,
) -> List[Dict[str, Any]]:
    """Return a list of {stat_id, min_value, max_value} for a mod's active stats.

    Skips empty entries (is_empty=True) and entries that fail to resolve via
    both inline stat_id and the optional stat_lookup fallback.
    """
    out: List[Dict[str, Any]] = []
    for s in mod.get("stats") or []:
        if not isinstance(s, dict):
            continue
        sid = resolve_stat_id(s, stat_lookup)
        if sid is None:
            continue
        out.append(
            {
                "stat_id": sid,
                "min_value": s.get("min_value", 0),
                "max_value": s.get("max_value", 0),
                "from_inline": bool(s.get("stat_id")),
            }
        )
    return out


def mod_value_range(mod: Dict[str, Any]) -> Optional[Dict[str, int]]:
    """Best-effort single-value range for a mod's primary stat.

    The legacy schema had top-level min_value/max_value. The current schema
    nests those per-stat. This helper returns the first non-empty stat's
    range, falling back to top-level fields when present (handles records
    from older extractions gracefully).

    Returns None when no resolvable stat exists.
    """
    for s in mod.get("stats") or []:
        if isinstance(s, dict) and not s.get("is_empty"):
            return {
                "min": s.get("min_value", 0),
                "max": s.get("max_value", 0),
            }
    # Legacy top-level fields, in case some old record sneaks in
    if "min_value" in mod or "max_value" in mod:
        return {
            "min": mod.get("min_value", 0),
            "max": mod.get("max_value", 0),
        }
    return None


def canonical_mods_path(data_dir: Path) -> Path:
    """The preferred mods file path. Falls back caller-side on missing.

    Args:
        data_dir: The project's DATA_DIR (.../poe2-mcp/data).
    """
    return data_dir / "game" / "mods" / "mods.json"


def legacy_mods_path(data_dir: Path) -> Path:
    """Pre-PR-#69 path. Identical content as of 2026-06-01 — both refer to
    the same extracted dump."""
    return data_dir / "poe2_mods_extracted.json"


def spawn_tags_path(data_dir: Path) -> Path:
    """Path to the mod SpawnTags map (item-class eligibility, Bug 3 fix).

    Produced by scripts/extract_mod_spawn_tags.py. Decoupled from the large
    mods.json so it can be loaded on its own.
    """
    return data_dir / "game" / "mods" / "spawn_tags.json"


# Cache: keyed by resolved file path so tests with different data dirs don't
# collide. Cleared implicitly per-process; the file is static between releases.
_SPAWN_TAGS_CACHE: Dict[str, Dict[str, list]] = {}


def load_spawn_tags(data_dir: Path) -> Dict[str, list]:
    """Read spawn_tags.json into {mod_id: [tag, ...]}.

    Returns an empty dict when the file is absent (older data release that
    predates the Bug 3 fix) — callers must degrade gracefully.
    """
    path = spawn_tags_path(data_dir)
    key = str(path)
    if key in _SPAWN_TAGS_CACHE:
        return _SPAWN_TAGS_CACHE[key]
    if not path.exists():
        _SPAWN_TAGS_CACHE[key] = {}
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        result = data.get("spawn_tags", {}) or {}
    except (OSError, json.JSONDecodeError) as e:
        logger.warning(f"load_spawn_tags: {e}")
        result = {}
    _SPAWN_TAGS_CACHE[key] = result
    return result


def available_spawn_tags(data_dir: Path) -> List[str]:
    """Sorted list of every distinct spawn tag present (for help/validation)."""
    tags = set()
    for tag_list in load_spawn_tags(data_dir).values():
        tags.update(tag_list)
    return sorted(tags)


def normalize_item_class(item_class: str) -> str:
    """Normalize a user-supplied item class / base type to a spawn-tag form.

    'Body Armour' -> 'body_armour', 'Wand' -> 'wand'. Matching against the
    actual tag set happens caller-side; this only canonicalizes casing/spacing.
    """
    return (item_class or "").strip().lower().replace(" ", "_").replace("-", "_")


def load_stat_lookup(data_dir: Path) -> Dict[int, str]:
    """Read data/game/stats/stats.json into a row_index -> stat_id dict.

    Returns an empty dict on any failure (file missing, parse error). The
    lookup is only used as a fallback — modern extractions have inline
    stat_id on each mod stat, so a missing stats.json is non-fatal.
    """
    stats_file = data_dir / "game" / "stats" / "stats.json"
    if not stats_file.exists():
        return {}
    try:
        with open(stats_file, "r", encoding="utf-8") as f:
            data = json.load(f)
        return {
            entry["row_index"]: entry["stat_id"]
            for entry in data.get("stats", [])
            if "row_index" in entry and "stat_id" in entry
        }
    except Exception as e:
        logger.warning(f"load_stat_lookup: {e}")
        return {}


# ---------------------------------------------------------------------------
# Crafting rules: one mod source for validate_item_mods / get_available_mods /
# get_mod_tiers.
# ---------------------------------------------------------------------------

# Fields the 0.5 r12 extraction lacks; a repoe-fork dump in data/game/versions/
# has them (scripts/fetch_repoe_data.py).
CRAFT_FIELDS = (
    "groups",
    "spawn_weights",
    "is_essence_only",
    "domain_name",
    "implicit_tags",
    "text",
)

# Explicit-affix limits by rarity. Not in any dump: the standard game rule.
# Base-specific exceptions are not modelled (no data).
AFFIX_LIMITS = {"normal": (0, 0), "magic": (1, 1), "rare": (3, 3)}

# Domains of mods and bases a player crafts on: equipment, jewels (misc),
# flasks and charms (flask).
PLAYER_DOMAINS = ("item", "misc", "flask")
# Domains whose mods are never on an item a player holds. Anything else outside
# PLAYER_DOMAINS (area: waystones, tablet, relics, unknown codes) is only unchecked.
_NEVER_ON_ITEMS = (
    "monster",
    "chest",
    "strongbox",
    "atlas",
    "heist_area",
    "heist_npc",
    "heist_trinket",
    "sentinel",
    "ultimatum_key",
)
_DOMAIN_NAMES = {code: name for name, code in DOMAIN_CODES.items()}

_CRAFT_CACHE: Dict[tuple, Dict[str, Any]] = {}
_COE_CACHE: Dict[tuple, Dict[str, Any]] = {}


def _read(path: Path, key: str):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f).get(key) or []


def _version_key(name: str) -> tuple:
    return tuple(int(p) if p.isdigit() else -1 for p in name.split("."))


def _versions_with(game_dir: Path, rel: str) -> List[Path]:
    """versions/<v>/<rel> files, newest version first."""
    root = game_dir / "versions"
    if not root.is_dir():
        return []
    dirs = [d for d in root.iterdir() if d.is_dir() and not d.name.startswith("_")]
    dirs.sort(key=lambda d: _version_key(d.name), reverse=True)
    return [d / rel for d in dirs if (d / rel).exists()]


def _has_craft_fields(mods: List[Dict[str, Any]]) -> bool:
    return any("spawn_weights" in m for m in mods)


def load_crafting_data(game_dir: Path) -> Dict[str, Any]:
    """Active data/game mods (+ bases), with crafting fields filled in.

    Returns {"mods": {mod_id: record}, "bases": {name_or_id_lower: record},
    "ambiguous_bases": {name_lower: [id]} (names missing from "bases"),
    "mods_source", "craft_source", "bases_source"}. craft_source / bases_source
    are None when no dump with groups / spawn weights / base tags is present:
    callers must then report those rules as unchecked.
    """
    mods_path = game_dir / "mods" / "mods.json"
    bases_path = game_dir / "base_items" / "base_items.json"
    # every file that can be picked below: re-fetching a dump keeps the folder mtime
    key = tuple(
        (str(p), p.stat().st_mtime if p.exists() else 0)
        for p in (
            mods_path,
            bases_path,
            *_versions_with(game_dir, "mods/mods.json"),
            *_versions_with(game_dir, "base_items/base_items.json"),
        )
    )
    if key in _CRAFT_CACHE:
        return _CRAFT_CACHE[key]

    mods = _read(mods_path, "mods") if mods_path.exists() else []
    out: Dict[str, Any] = {
        "mods": {m["mod_id"]: m for m in mods},
        "bases": {},
        "ambiguous_bases": {},
        "mods_source": "data/game/mods/mods.json" if mods else None,
        "craft_source": None,
        "bases_source": None,
    }
    if _has_craft_fields(mods):
        out["craft_source"] = out["mods_source"]
    else:
        for path in _versions_with(game_dir, "mods/mods.json"):
            extra = _read(path, "mods")
            if not _has_craft_fields(extra):
                continue
            for m in extra:
                rec = out["mods"].get(m["mod_id"])
                if rec is not None:
                    rec.update({k: m[k] for k in CRAFT_FIELDS if k in m})
            out["craft_source"] = path.relative_to(game_dir.parent.parent).as_posix()
            break

    candidates = [bases_path] + _versions_with(game_dir, "base_items/base_items.json")
    for path in candidates:
        if not path.exists():
            continue
        raw = _read(path, "base_items")
        records = list(raw.values()) if isinstance(raw, dict) else raw
        if not any("tags" in b for b in records):
            continue
        # Released first, so a shared name resolves to the droppable base.
        records = sorted(records, key=lambda b: b.get("release_state", "released") != "released")
        by_name: Dict[str, List[Dict[str, Any]]] = {}
        for b in records:
            if (b.get("domain") or "item") not in PLAYER_DOMAINS:
                continue
            out["bases"].setdefault(b["id"].lower(), b)
            by_name.setdefault((b.get("name") or "").lower(), []).append(b)
        for name, same in by_name.items():
            released = [b for b in same if b.get("release_state", "released") == "released"]
            rivals = released or same
            # Energy Blade: one- and two-handed. Picking one would be a guess,
            # so the name stays unresolved and only the ids work.
            if len({(b.get("domain") or "item", tuple(b.get("tags") or ())) for b in rivals}) > 1:
                out["ambiguous_bases"][name] = [b["id"] for b in rivals]
            else:
                out["bases"].setdefault(name, rivals[0])
        out["bases_source"] = path.relative_to(game_dir.parent.parent).as_posix()
        break

    _CRAFT_CACHE.clear()
    _CRAFT_CACHE[key] = out
    return out


def mod_domain(mod: Dict[str, Any]) -> str:
    name = mod.get("domain_name")
    if name:
        return name
    return _DOMAIN_NAMES.get(mod.get("domain"), f"code {mod.get('domain')}")


def validate_mods(
    mod_ids: List[str],
    data: Dict[str, Any],
    item_level: int = 83,
    rarity: str = "rare",
    base: Optional[str] = None,
    allow_essence: bool = False,
    allow_desecrated: bool = False,
) -> Dict[str, Any]:
    """Check explicit affixes against the game data.

    Returns {"verdict": "INVALID" | "VALID" | "NOT CONFIRMED", "violations":
    [{"mod_id", "rule", "reason"}], "unchecked": [reason], "mods": [record],
    "prefixes", "suffixes", "base": record | None}. VALID only when every rule
    was checked; with no violations but gaps in the data it is NOT CONFIRMED.
    """
    mods_db = data["mods"]
    violations: List[Dict[str, str]] = []
    unchecked: List[str] = []

    def bad(mod_id: str, rule: str, reason: str) -> None:
        violations.append({"mod_id": mod_id, "rule": rule, "reason": reason})

    found = []
    for mod_id in mod_ids:
        mod = mods_db.get(mod_id)
        if mod is None:
            bad(mod_id, "exists", "no such mod id in the active data")
        else:
            found.append(mod)

    base_rec = None
    if base:
        base_rec = data["bases"].get(base.strip().lower())
        if base_rec is None:
            # A typo is not an impossible item.
            why = "not found" if data["bases"] else "no base_items data with tags"
            ids = data.get("ambiguous_bases", {}).get(base.strip().lower())
            if ids:
                why = f"ambiguous name, pass one of the ids {', '.join(ids)}"
            unchecked.append(f"base '{base}': {why}, spawn tags not checked")
    else:
        unchecked.append("base: not given, spawn tags not checked")

    has_craft = data.get("craft_source") is not None
    for mod in found:
        mod_id = mod["mod_id"]
        domain = mod_domain(mod)
        gen = mod.get("generation_type_name", "")
        base_domain = (base_rec.get("domain") or "item") if base_rec else None
        if domain == "desecrated":
            if not allow_desecrated:
                unchecked.append(f"{mod_id}: desecrated mod, set allow_desecrated to accept it")
        elif base_domain is not None and domain != base_domain:
            bad(mod_id, "domain", f"domain '{domain}', base {base_rec['name']} is '{base_domain}'")
        elif domain in _NEVER_ON_ITEMS:
            bad(mod_id, "domain", f"domain '{domain}' mods never appear on player items")
        elif domain not in PLAYER_DOMAINS:
            unchecked.append(f"{mod_id}: domain '{domain}' is not modelled")
        if gen not in ("PREFIX", "SUFFIX"):
            bad(mod_id, "generation_type", f"{gen}, not an explicit prefix/suffix")
        if mod.get("is_essence_only") and not allow_essence:
            bad(mod_id, "essence", "essence-only mod (allow_essence not set)")
        req = mod.get("level_requirement", 0)
        if req > item_level:
            bad(mod_id, "item_level", f"requires ilvl {req}, item is ilvl {item_level}")
        special = (allow_essence and mod.get("is_essence_only")) or domain == "desecrated"
        if base_rec is not None and "spawn_weights" not in mod and has_craft:
            unchecked.append(f"{mod_id}: no spawn weights in the dump, base not checked")
        if base_rec is not None and "spawn_weights" in mod and not special:
            sw = mod["spawn_weights"]
            if spawn_weight(sw, base_rec["tags"]) == 0:
                first = next((w["tag"] for w in sw if w["tag"] in base_rec["tags"]), None)
                why = f"first matching tag '{first}' has weight 0" if first else "no tag matches"
                bad(
                    mod_id,
                    "base",
                    f"cannot roll on {base_rec['name']} (tags {base_rec['tags']}): {why}",
                )

    if found and not has_craft:
        unchecked.append(
            "mod groups, spawn tags, essence-only flag: the active data has no "
            "groups/spawn_weights "
            "and no dump in data/game/versions/ (run scripts/fetch_repoe_data.py)"
        )
    elif base_rec is not None and any(
        (allow_essence and m.get("is_essence_only")) or mod_domain(m) == "desecrated" for m in found
    ):
        unchecked.append("essence/desecrated mods: their base restrictions are not in the data")

    # Groups: two mods sharing a group cannot coexist. The same id twice always clashes.
    seen: Dict[str, str] = {}
    for mod in found:
        groups = mod.get("groups") if has_craft else None
        for g in groups if groups is not None else ["id:" + mod["mod_id"]]:
            if g in seen:
                bad(mod["mod_id"], "group", f"shares group '{g}' with {seen[g]}")
            else:
                seen[g] = mod["mod_id"]

    prefixes = sum(1 for m in found if m.get("generation_type_name") == "PREFIX")
    suffixes = sum(1 for m in found if m.get("generation_type_name") == "SUFFIX")
    limits = AFFIX_LIMITS.get(rarity)
    domains = {mod_domain(m) for m in found} | ({base_rec.get("domain")} if base_rec else set())
    if rarity == "rare" and domains & {"misc", "flask"}:
        unchecked.append("affix limits: rare jewel/flask limits are not modelled")
    elif limits is None:
        unchecked.append(f"affix limits: no rule for rarity '{rarity}'")
    else:
        for kind, n, cap in (("prefix", prefixes, limits[0]), ("suffix", suffixes, limits[1])):
            if n > cap:
                bad("-", "affix_limit", f"{n} {kind}es, a {rarity} item allows {cap}")

    verdict = "INVALID" if violations else ("NOT CONFIRMED" if unchecked else "VALID")
    return {
        "verdict": verdict,
        "violations": violations,
        "unchecked": unchecked,
        "mods": found,
        "prefixes": prefixes,
        "suffixes": suffixes,
        "base": base_rec,
    }


def mod_pool(
    data: Dict[str, Any],
    base: Dict[str, Any],
    item_level: int,
    existing_ids: List[str],
    rarity: str = "rare",
) -> Dict[str, Any]:
    """Prefixes/suffixes that can roll on `base` at `item_level` next to `existing_ids`.

    Returns {"pool" | "too_high": {"PREFIX"|"SUFFIX": {group: [mod]}}, "blocked":
    {"PREFIX"|"SUFFIX": {group, ...}}, "occupied": {group: mod_id}, "unknown":
    [mod_id], "free": (prefixes, suffixes) | None, "excluded": {reason: count}}.
    Callers must check data["craft_source"] first: without spawn weights the pool
    is empty.
    """
    # ponytail: tags added by mods already on the item (adds_tags) are ignored,
    # as in validate_mods; take base tags + adds_tags if a case shows up.
    kinds = ("PREFIX", "SUFFIX")
    base_domain = base.get("domain") or "item"
    occupied: Dict[str, str] = {}
    unknown: List[str] = []
    used = dict.fromkeys(kinds, 0)
    for mod_id in existing_ids:
        mod = data["mods"].get(mod_id)
        if mod is None:
            unknown.append(mod_id)
            continue
        for g in mod.get("groups") or ["id:" + mod_id]:
            occupied.setdefault(g, mod_id)
        if mod.get("generation_type_name") in used:
            used[mod["generation_type_name"]] += 1

    pool: Dict[str, Dict[str, list]] = {k: {} for k in kinds}
    too_high: Dict[str, Dict[str, list]] = {k: {} for k in kinds}
    blocked: Dict[str, set] = {k: set() for k in kinds}
    excluded: Dict[str, int] = {}

    def skip(reason: str) -> None:
        excluded[reason] = excluded.get(reason, 0) + 1

    for mod in sorted(data["mods"].values(), key=lambda m: m.get("level_requirement", 0)):
        kind = mod.get("generation_type_name")
        domain = mod_domain(mod)
        if kind not in kinds or domain not in (*PLAYER_DOMAINS, "desecrated"):
            continue
        if "spawn_weights" not in mod:
            if domain == base_domain:
                skip("no spawn weights in the dump, not checked")
            continue
        if spawn_weight(mod["spawn_weights"], base["tags"]) == 0:
            continue
        if domain == "desecrated":
            skip("desecrated (Abyss) mods, not part of the normal pool")
        elif domain != base_domain:
            kinds_of = {"item": "equipment", "misc": "jewel", "flask": "flask/charm"}
            skip(
                f"{kinds_of[domain]} mods: their spawn tags match, but they never roll "
                f"on {kinds_of.get(base_domain, base_domain)} bases"
            )
        elif mod.get("is_essence_only"):
            skip("essence-only")
        else:
            groups = mod.get("groups") or ["id:" + mod["mod_id"]]
            key = ", ".join(groups)
            if any(g in occupied for g in groups):
                blocked[kind].add(key)
            else:
                target = too_high if mod.get("level_requirement", 0) > item_level else pool
                target[kind].setdefault(key, []).append(mod)

    limits = AFFIX_LIMITS.get(rarity)
    if rarity == "rare" and base_domain in ("misc", "flask"):
        limits = None  # not modelled, as in validate_mods
    free = None
    if limits is not None:
        free = tuple(max(cap - used[k], 0) for k, cap in zip(kinds, limits))
    return {
        "pool": pool,
        "too_high": too_high,
        "blocked": blocked,
        "occupied": occupied,
        "unknown": unknown,
        "free": free,
        "excluded": excluded,
    }


def load_coe_weights(game_dir: Path) -> Optional[Dict[str, Any]]:
    """data/game/mods/coe_weights.json (scripts/fetch_coe_weights.py), or None.

    Community-estimated mod weights from Craft of Exile, keyed
    weights[mod_id][coe_base_id]; bases maps base item names to coe_base_id.
    Not game data: always show them with the source, version and date.
    """
    path = game_dir / "mods" / "coe_weights.json"
    if not path.exists():
        return None
    key = (str(path), path.stat().st_mtime)
    if key not in _COE_CACHE:
        _COE_CACHE.clear()
        with open(path, "r", encoding="utf-8") as f:
            _COE_CACHE[key] = json.load(f)
    return _COE_CACHE[key]


def pool_chances(
    mods: Iterable[Dict[str, Any]], coe: Optional[Dict[str, Any]], base_name: str
) -> Optional[Dict[str, Any]]:
    """Weights and chances of `mods` (one kind, the available pool) on a base.

    chance = weight / sum of weights of the pool mods that have one. Returns
    {"weights": {mod_id: w}, "chances": {mod_id: p}, "missing": [mod_id]} or
    None when CoE has no weights for this base.
    """
    base_id = (coe or {}).get("bases", {}).get(base_name)
    if base_id is None:
        return None
    weights: Dict[str, int] = {}
    missing: List[str] = []
    for mod in mods:
        w = coe["weights"].get(mod["mod_id"], {}).get(base_id)
        if w is None:
            missing.append(mod["mod_id"])
        else:
            weights[mod["mod_id"]] = w
    total = sum(weights.values())
    chances = {k: w / total for k, w in weights.items()} if total else {}
    return {"weights": weights, "chances": chances, "missing": missing}
