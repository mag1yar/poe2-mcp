"""Parse the item text PoE2 puts on the clipboard (Ctrl+C / Ctrl+Alt+C).

The text is blocks separated by ``--------``: a header (class, rarity, name,
base), then properties, requirements, sockets, item level, modifiers and flags.
Ctrl+Alt+C additionally puts ``{ Prefix Modifier "x" (Tier: N) — tags }`` above
each modifier. Anything not recognised ends up in ``unparsed``; nothing is
dropped. Modifiers are matched to game data only when the answer is unambiguous,
otherwise ``match`` is None.
"""

from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Optional

try:
    from ..data import game_data
    from ..mod_data import iter_resolved_stats
except ImportError:
    from src.data import game_data
    from src.mod_data import iter_resolved_stats

_BASE_ITEMS = Path(__file__).resolve().parents[2] / "data/game/base_items/base_items.json"
_TRADE_STATS_RU = Path(__file__).resolve().parents[2] / "data/game/i18n/trade_stats_ru.json"

_SEPARATOR = "--------"
_MAX_CHARS = 20_000  # real items are ~2k; the text is untrusted input
_UNUSABLE = "You cannot use this item. Its stats will be ignored"
_FLAGS = {
    "Corrupted": "corrupted",
    "Twice Corrupted": "twice_corrupted",
    "Mirrored": "mirrored",
    "Sanctified": "sanctified",
    "Unmodifiable": "unmodifiable",
    "Fractured Item": "fractured",
}
_UNIDENTIFIED = re.compile(r"^Unidentified(?: \(Tier (\d+)\))?$")
_HELP = (
    "Right click",
    "Right Click",
    "Shift click",
    "Place into",
    "Place an item",
    "Place one or more",
    "Can be used",
    "Can only be equipped",
    "Used automatically",
    "Take this item",
    "This item can",
    "Travel to",
)
_LINE_TAG = re.compile(r" \((rune|implicit|enchant|desecrated|fractured|crafted)\)$")
_MOD_HEADER = re.compile(
    r"^\{ (?P<kind>[^\"—]+?)"
    r"(?: \"(?P<name>[^\"]*)\")?"
    r"(?: \(Tier: (?P<tier>\d+)\))?"
    r"(?: \(Rank: (?P<rank>\d+)\))?"
    r"(?: — (?P<tags>.*?))? \}$"
)
_HEADER_KINDS = {
    "Prefix Modifier": "prefix",
    "Suffix Modifier": "suffix",
    "Implicit Modifier": "implicit",
    "Enhancement": "enchant",
    "Corruption Enhancement": "enchant",
    "Unique Modifier": "unique",
    "Vaal Unique Modifier": "unique",
}
_UNSCALABLE = " — Unscalable Value"
# A roll followed by its range: "109(100-119)", "+4(3)", "-9(-10--5)".
_ROLL_RANGE = re.compile(r"(?<=\d)\((-?\d+(?:\.\d+)?)(?:-(-?\d+(?:\.\d+)?))?\)")
_NUMBER = re.compile(r"[+-]?\d+(?:\.\d+)?")
_NON_GEAR = ("Currency", "Gem")
_RARITIES = ("Normal", "Magic", "Rare", "Unique", *_NON_GEAR)

# Russian client: the structural wording, ru -> en, applied line by line before
# parsing. Mod lines stay Russian and are matched through the trade stat texts.
# Only wording seen in real Russian copies; the rest passes through to unparsed.
_RU_LINES = [
    (r"^Класс предмета: ", "Item Class: "),
    # Normal..Unique: official ru/en trade2 /data/filters (rarity option).
    # Currency and Gem: best knowledge, not yet confirmed by a live ru copy.
    (r"^Редкость: Обычный$", "Rarity: Normal"),
    (r"^Редкость: Волшебный$", "Rarity: Magic"),
    (r"^Редкость: Редкий$", "Rarity: Rare"),
    (r"^Редкость: Уникальный$", "Rarity: Unique"),
    (r"^Редкость: Валюта$", "Rarity: Currency"),
    (r"^Редкость: Камень$", "Rarity: Gem"),
    (r"^Редкость: ", "Rarity: "),
    (r"^Требуется: ", "Requires: "),
    (r"^Гнезда: ", "Sockets: "),
    (r"^Уровень предмета: ", "Item Level: "),
    (r"^Расколотый предмет$", "Fractured Item"),
    (r"^Неопознано \((\d+) уровень\)$", r"Unidentified (Tier \1)"),
    (r"^Качество: ", "Quality: "),
    (r"^Физический урон: ", "Physical Damage: "),
    (r"^Урон от стихий: ", "Elemental Damage: "),
    (r"^Шанс крит\. попадания: ", "Critical Hit Chance: "),
    (r"^Атак в секунду: ", "Attacks per Second: "),
    (r"^Время перезарядки: ", "Reload Time: "),
    (r"^Уклонение: ", "Evasion Rating: "),
    (r"^Энергетический щит: ", "Energy Shield: "),
    # requirements: "Уровень 78, 89 Сила, 89 Ловк, 59 Инт"
    (r"(?<=^Requires: )Уровень (?=\d)", "Level "),
    (r"(?<=\d) Сила\b", " Str"),
    (r"(?<=\d) Ловк\b", " Dex"),
    (r"(?<=\d) Инт\b", " Int"),
    # Ctrl+Alt+C headers: { Расколотое Префикс "x" (Уровень: 2) — ... }
    (r"^\{ Собственное свойство(?= [—}])", "{ Implicit Modifier"),
    (r"^\{ Расколотое ", "{ Fractured "),
    (r"^\{ Очернённое ", "{ Desecrated "),
    (r"^\{ Ремесленное ", "{ Crafted "),
    (r"^\{ ((?:\w+ )*)Префикс(?= [\"(—}])", r"{ \1Prefix Modifier"),
    (r"^\{ ((?:\w+ )*)Суффикс(?= [\"(—}])", r"{ \1Suffix Modifier"),
    (r"(?<=\") \(Уровень: (\d+)\)", r" (Tier: \1)"),
]
_RU_LINES = [(re.compile(pattern), repl) for pattern, repl in _RU_LINES]


def _from_russian(line: str) -> str:
    for pattern, repl in _RU_LINES:
        line = pattern.sub(repl, line)
    return line


def parse_item_text(text: str) -> Dict[str, Any]:
    """Parse one item's clipboard text. Raises ValueError if it is not an item."""
    if len(text or "") > _MAX_CHARS:
        raise ValueError(f"Item text too long: over {_MAX_CHARS} characters")
    lines = [ln.rstrip() for ln in (text or "").lstrip("﻿").strip().splitlines()]
    language = "ru" if lines and lines[0].startswith("Класс предмета:") else "en"
    if language == "ru":
        lines = [_from_russian(ln.strip()) for ln in lines]
    sections: List[List[str]] = [[]]
    unusable = False
    for line in lines:
        if line.strip() == _SEPARATOR:
            sections.append([])
        elif line.strip() == _UNUSABLE:
            unusable = True
        elif line.strip():
            sections[-1].append(line.strip())
    sections = [s for s in sections if s]

    # The "cannot use" warning is followed by its own separator before the name.
    if unusable and len(sections) > 1 and all(": " in ln for ln in sections[0]):
        sections[:2] = [sections[0] + sections[1]]
    header = sections[0] if sections else []
    item: Dict[str, Any] = {
        "language": language,
        "item_class": None,
        "rarity": None,
        "name": None,
        "base_type": None,
        "base_type_guessed": False,
        "item_level": None,
        "requirements": {},
        "quality": None,
        "properties": {},
        "property_lines": [],
        "sockets": [],
        "stack_size": None,
        "grants_skills": [],
        "mods": [],
        "flags": dict.fromkeys((*_FLAGS.values(), "unidentified", "desecrated", "unusable"), False),
        "unidentified_tier": None,
        "note": None,
        "flavour_text": [],
        "description": [],
        "unparsed": [],
        "warnings": [],
    }
    item["flags"]["unusable"] = unusable
    names = []
    for line in header:
        if line.startswith("Item Class: "):
            item["item_class"] = line[len("Item Class: ") :]
        elif line.startswith("Rarity: "):
            item["rarity"] = line[len("Rarity: ") :]
        else:
            names.append(line)
    if not item["rarity"] or not names:
        raise ValueError("Not PoE2 item text: expected 'Rarity:' and a name in the first block")
    item["name"] = names[0]
    if len(names) > 1:
        item["base_type"] = names[1]
    item["unparsed"].extend(names[2:])
    if language == "ru" and item["rarity"] not in _RARITIES:
        item["warnings"].append(
            f"Unknown Russian rarity {item['rarity']!r}: rarity-specific parsing is skipped"
        )
    if not _trade_stats():
        lost = "Russian mods" if language == "ru" else "mods known only by trade wording"
        item["warnings"].append(f"{_TRADE_STATS_RU.name} missing: {lost} are not matched")

    advanced = any(ln.startswith("{ ") for ln in lines)
    explicit_seen = False
    for index, section in enumerate(sections[1:]):
        first = section[0]
        if all(ln in _FLAGS or _UNIDENTIFIED.match(ln) for ln in section):
            for line in section:
                unid = _UNIDENTIFIED.match(line)
                if unid:
                    item["flags"]["unidentified"] = True
                    item["unidentified_tier"] = int(unid[1]) if unid[1] else None
                else:
                    item["flags"][_FLAGS[line]] = True
        elif first.startswith("Note: "):
            item["note"] = first[len("Note: ") :]
            item["unparsed"].extend(section[1:])
        elif first.startswith(("Requires:", "Requirements:")):
            _requirements(item, section)
        elif first.startswith("Sockets: "):
            item["sockets"] = first[len("Sockets: ") :].split()
            item["unparsed"].extend(section[1:])
        elif first.startswith("Item Level: "):
            item["item_level"] = int(first[len("Item Level: ") :])
            item["unparsed"].extend(section[1:])
        elif first.startswith("Stack Size: "):
            current, _, maximum = first[len("Stack Size: ") :].replace(",", "").partition("/")
            item["stack_size"] = {"current": int(current), "max": int(maximum)}
            _properties(item, section[1:])
        elif first.startswith("Grants Skill: "):
            for line in section:
                key = "grants_skills" if line.startswith("Grants Skill: ") else "unparsed"
                item[key].append(line.removeprefix("Grants Skill: "))
        elif any(ln.startswith("{ ") for ln in section):
            _advanced_mods(item, section)
        elif any(_LINE_TAG.search(ln) for ln in section):
            _plain_mods(item, section)
        elif first.startswith(_HELP):
            item["description"].extend(section)
        elif item["item_level"] is None and index == 0:
            if item["rarity"] == "Currency":
                item["description"].extend(section)
            else:
                _properties(item, section)
        elif item["rarity"] in _NON_GEAR:
            item["description"].extend(section)
        elif item["rarity"] == "Unique" and not advanced and _is_lore(section):
            item["flavour_text"] = section
        elif item["item_level"] is not None and not (advanced or explicit_seen):
            explicit_seen = True
            _plain_mods(item, section)
        elif item["rarity"] == "Unique" and not item["flavour_text"]:
            item["flavour_text"] = section
        else:
            item["unparsed"].extend(section)

    quality = re.match(r"\+?(\d+)%", item["properties"].get("Quality", ""))
    item["quality"] = int(quality[1]) if quality else None
    for flag in ("fractured", "desecrated"):
        item["flags"][flag] = item["flags"].get(flag, False) or any(m[flag] for m in item["mods"])
    # An unidentified rare/unique has no name yet: its only header line is the base.
    if item["flags"]["unidentified"] and item["rarity"] in ("Rare", "Unique") and len(names) == 1:
        item["name"], item["base_type"] = None, names[0].removeprefix("Superior ")
    if not item["base_type"]:
        item["base_type"] = _base_type(item)
        # a magic item's one-line name hides the base among the affix names
        item["base_type_guessed"] = bool(item["base_type"]) and item["rarity"] == "Magic"
    if language == "ru" and re.search("[а-яё]", item["base_type"] or "", re.IGNORECASE):
        item["warnings"].append(
            f"base_type {item['base_type']!r} is Russian: game data lookups need the English name"
        )
    match = _match_russian if language == "ru" else _match
    for mod in item["mods"]:
        mod["match"] = match(mod, item["properties"])
        del mod["lines"]
    return item


def _is_lore(section: List[str]) -> bool:
    """No numbers and no wording the game data knows: not a modifier block."""
    return not any(re.search(r"\d", ln) or _templates().get(_skeleton(ln)) for ln in section)


def _clean(value: str) -> str:
    return re.sub(r" \((?:augmented|unmet|fire|cold|lightning|chaos|physical)\)", "", value)


def _properties(item: Dict[str, Any], lines: List[str]) -> None:
    for line in lines:
        key, sep, value = line.partition(": ")
        if sep:
            item["properties"][key] = _clean(value)
        else:
            item["property_lines"].append(_clean(line))


def _requirements(item: Dict[str, Any], section: List[str]) -> None:
    req = item["requirements"]
    names = {"level": "level", "str": "str", "strength": "str", "dex": "dex"}
    names.update({"dexterity": "dex", "int": "int", "intelligence": "int"})
    for raw in section:
        line = _clean(raw)
        if line == "Requirements:":
            continue
        parts = line.removeprefix("Requires: ").split(", ")
        for part in parts:
            # "Level 28" / "Level: 28" / "57 Str"
            m = re.fullmatch(r"(Level):? (\d+)|(\d+) ([A-Za-z]+)", part.strip())
            key = m and names.get((m[1] or m[4]).lower())
            if key:
                req[key] = int(m[2] or m[3])
            else:  # e.g. "Spear, Bow, Crossbow" weapon requirement on gems
                req.setdefault("other", []).append(part.strip())


def _mod(kind: str, lines: List[str], header: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    mod: Dict[str, Any] = {
        "type": kind,
        "text": "",
        "lines": [],
        "name": None,
        "tier": None,
        "rank": None,
        "tags": [],
        "values": [],
        "ranges": [],
        "fractured": False,
        "desecrated": False,
        "crafted": False,
        "unscalable": False,
        "reminder": [],
        **(header or {}),
    }
    for line in lines:
        _add_line(mod, line)
    return mod


def _plain_mods(item: Dict[str, Any], section: List[str]) -> None:
    """One mod per line; a "(reminder)" line belongs to the mod above it."""
    mod = None
    for line in section:
        if not (line.startswith("(") and line.endswith(")")):
            mod = _mod("explicit", [line])
            item["mods"].append(mod)
        elif mod:
            mod["reminder"].append(line)
        else:
            item["unparsed"].append(line)


def _add_line(mod: Dict[str, Any], line: str) -> None:
    if line.startswith("(") and line.endswith(")"):
        mod["reminder"].append(line)
        return
    while tag := _LINE_TAG.search(line):
        line = line[: tag.start()]
        if tag[1] in ("rune", "implicit", "enchant"):
            mod["type"] = tag[1]
        else:
            mod[tag[1]] = True
    if line.endswith(_UNSCALABLE):
        line = line[: -len(_UNSCALABLE)]
        mod["unscalable"] = True
    for low, high in _ROLL_RANGE.findall(line):
        mod["ranges"].append([_num(low), _num(high or low)])
    line = _ROLL_RANGE.sub("", line)
    mod["values"] += [_num(n) for n in _NUMBER.findall(line)]
    mod["lines"].append(line)
    mod["text"] = "\n".join(mod["lines"])


def _num(text: str) -> float:
    value = float(text)
    return int(value) if value.is_integer() else value


def _advanced_mods(item: Dict[str, Any], section: List[str]) -> None:
    mod = None
    for line in section:
        if line.startswith("{ "):
            mod = None
            head = _MOD_HEADER.match(line)
            if not head:
                item["unparsed"].append(line)
                continue
            kind = head["kind"]
            prefixes = {}
            while (word := kind.split(" ", 1)[0]) in ("Fractured", "Desecrated", "Crafted"):
                prefixes[word.lower()] = True
                kind = kind[len(word) + 1 :]
            if kind not in _HEADER_KINDS:
                item["unparsed"].append(line)
            tags = (head["tags"] or "").split(" — ")[0]
            mod = _mod(
                _HEADER_KINDS.get(kind, "unknown"),
                [],
                {
                    "name": head["name"],
                    "tier": int(head["tier"]) if head["tier"] else None,
                    "rank": int(head["rank"]) if head["rank"] else None,
                    # "— 22% Increased" is a magnitude note, not a tag list
                    "tags": (
                        [] if tags.endswith("Increased") else [t for t in tags.split(", ") if t]
                    ),
                    **prefixes,
                },
            )
            item["mods"].append(mod)
        elif line.startswith("Grants Skill: "):
            item["grants_skills"].append(line.removeprefix("Grants Skill: "))
        elif mod is None:
            item["unparsed"].append(line)
        else:
            _add_line(mod, line)


def _base_type(item: Dict[str, Any]) -> Optional[str]:
    """Base type of a one-line name: the longest known base name inside it."""
    name = item["name"].removeprefix("Superior ")
    for mod in item["mods"]:
        if mod["name"] and mod["type"] == "prefix":
            name = name.removeprefix(mod["name"] + " ")
        elif mod["name"] and mod["type"] == "suffix":
            name = name.removesuffix(" " + mod["name"])
    if item["rarity"] in _NON_GEAR:
        return None
    padded = f" {name} "
    found = [base for base in _base_names() if f" {base} " in padded]
    return max(found, key=len) if found else None


@lru_cache(maxsize=1)
def _base_names() -> frozenset:
    try:
        data = json.loads(_BASE_ITEMS.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return frozenset()
    return frozenset(b["name"] for b in data["base_items"].values() if b.get("name"))


# --- matching against game data ---------------------------------------------


def _skeleton(text: str) -> str:
    """Collapse a stat line or description template to its wording."""
    text = re.sub(r"\[([^\[\]]*)\]", lambda m: m[1].split("|", 1)[-1], text)
    text = re.sub(r"\{[^{}]*\}", "#", text)
    return _NUMBER.sub("#", text).replace("+#", "#").strip().lower()


@lru_cache(maxsize=1)
def _templates() -> Dict[str, set]:
    """{wording: {stat_id tuple, ...}} from the item stat descriptions."""
    data = game_data.load_stat_descriptions_file("stat_descriptions.json") or {}
    index: Dict[str, set] = {}
    for record in data.get("descriptions") or []:
        for variant in record.get("variants") or []:
            key = _skeleton(variant.get("template") or "")
            index.setdefault(key, set()).add(tuple(record["stat_ids"]))
    return index


@lru_cache(maxsize=1)
def _mods_by_name() -> Dict[tuple, list]:
    index: Dict[tuple, list] = {}
    for mod in (game_data.load_mods() or {}).get("mods", []):
        key = (mod.get("display_name"), mod.get("generation_type_name"))
        index.setdefault(key, []).append(mod)
    return index


def _wording(text: str) -> set:
    """Stat id tuples for one English wording; trade texts cover what we lack."""
    key = _skeleton(text)
    return _templates().get(key) or _trade_en().get(key, set())


def _combos(parts: List[set]) -> set:
    """A mod over several lines: one stat tuple per line, concatenated."""
    combos = {()}
    for options in parts:
        combos = {done + ids for done in combos for ids in options}
    return combos - {()}


def _text_candidates(lines: List[str]) -> set:
    whole = _wording("\n".join(lines))
    return _combos([whole] if whole else [_wording(line) for line in lines])


# Local stat id -> item properties that must all be there for the stat to be local.
_ARMOUR, _EVASION, _SHIELD = "Armour", "Evasion Rating", "Energy Shield"
_WEAPON = ("Attacks per Second",)
_LOCAL_PROPERTY = {
    "local_base_physical_damage_reduction_rating": (_ARMOUR,),
    "local_physical_damage_reduction_rating_+%": (_ARMOUR,),
    "local_base_evasion_rating": (_EVASION,),
    "local_evasion_rating_+%": (_EVASION,),
    "local_energy_shield": (_SHIELD,),
    "local_energy_shield_+%": (_SHIELD,),
    "local_armour_and_evasion_+%": (_ARMOUR, _EVASION),
    "local_armour_and_energy_shield_+%": (_ARMOUR, _SHIELD),
    "local_evasion_and_energy_shield_+%": (_EVASION, _SHIELD),
    "local_evasion_rating_and_energy_shield": (_EVASION, _SHIELD),
    "local_physical_damage_+%": _WEAPON,
    "local_weapon_no_physical_damage": (),  # companion of "% increased Physical Damage"
    **{
        f"local_{end}_added_{damage}_damage": _WEAPON
        for end in ("minimum", "maximum")
        for damage in ("physical", "fire", "cold", "lightning", "chaos")
    },
}
# Not a hybrid: the rune stat for whatever defences the item has (seen on
# Evasion-only boots), so any one of the three is enough.
_ALL_DEFENCES = "local_armour_and_evasion_and_energy_shield_+%"


def _is_local_here(stat_id: str, properties: Dict[str, str]) -> bool:
    if stat_id == _ALL_DEFENCES:
        return any(prop in properties for prop in (_ARMOUR, _EVASION, _SHIELD))
    needed = _LOCAL_PROPERTY.get(stat_id)
    return needed is not None and all(prop in properties for prop in needed)


def _pick_local(candidates: set, properties: Dict[str, str]) -> set:
    """Same wording, local or global: the item's own property means local.

    Without that property nothing is dropped, so the mod stays unmatched.
    """
    local = [c for c in candidates if all(i.startswith("local_") for i in c)]
    if len(candidates) > 1 and len(local) == 1:
        if all(_is_local_here(i, properties) for i in local[0]):
            return set(local)
    return candidates


def _match_by_affix(mod: Dict[str, Any], candidates: set) -> Optional[Dict[str, Any]]:
    """Affix name + every printed roll range must single out one data mod."""
    if not (mod["name"] and mod["ranges"] and mod["type"] in ("prefix", "suffix")):
        return None
    wanted = [sorted(abs(v) for v in r) for r in mod["ranges"] if r[0] != r[1]]
    hits = []
    for candidate in _mods_by_name().get((mod["name"], mod["type"].upper()), []):
        stats = iter_resolved_stats(candidate)
        have = [sorted((abs(s["min_value"]), abs(s["max_value"]))) for s in stats]
        if wanted and all(w in have for w in wanted):
            hits.append((candidate["mod_id"], [s["stat_id"] for s in stats]))
    if len(hits) > 1:  # same name and rolls: let the wording decide
        hits = [hit for hit in hits if tuple(hit[1]) in candidates]
    elif candidates:
        # A single hit must still say what is printed. The data may add hidden
        # stats (waystones) or lack the "no physical damage" companion flag.
        hits = [
            hit
            for hit in hits
            if any(set(c) - {"local_weapon_no_physical_damage"} <= set(hit[1]) for c in candidates)
        ]
    if len(hits) != 1:
        return None
    return {"mod_id": hits[0][0], "stat_ids": hits[0][1]}


def _match(mod: Dict[str, Any], properties: Dict[str, str]) -> Optional[Dict[str, Any]]:
    candidates = _pick_local(_text_candidates(mod["lines"]), properties)
    by_affix = _match_by_affix(mod, candidates)
    if by_affix:
        return by_affix
    if len(candidates) != 1:  # several records share a wording: do not pick one
        return None
    return {"mod_id": None, "stat_ids": list(next(iter(candidates)))}


# --- Russian client ------------------------------------------------------------

_LOCAL = re.compile(r" \((?:Local|На предмете)\)$")


@lru_cache(maxsize=1)
def _trade_stats() -> list:
    try:
        data = json.loads(_TRADE_STATS_RU.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    return list(data["stats"].values())


def _trade_ids(texts: Dict[str, Any]) -> set:
    # quality_display_* stats are display helpers, never on a mod
    return {
        tuple(i for i in stat_ids if not i.startswith("quality_display_"))
        for stat_ids in texts.get("ids") or []
    }


@lru_cache(maxsize=1)
def _trade_en() -> Dict[str, set]:
    """{English trade wording: {stat id tuple}}."""
    index: Dict[str, set] = {}
    for texts in _trade_stats():
        index.setdefault(_skeleton(_LOCAL.sub("", texts["en"])), set()).update(_trade_ids(texts))
    return index


@lru_cache(maxsize=1)
def _ru_to_en() -> Dict[str, tuple]:
    """{Russian wording: ({English trade text}, {stat id tuple})} from the trade texts."""
    index: Dict[str, tuple] = {}
    for texts in _trade_stats():
        english, ids = index.setdefault(_skeleton(_LOCAL.sub("", texts["ru"])), (set(), set()))
        english.add(_LOCAL.sub("", texts["en"]))
        ids.update(_trade_ids(texts))
    return index


def _english(text: str) -> tuple:
    """English wordings and stat id tuples one Russian mod text can stand for."""
    english, ids = _ru_to_en().get(_skeleton(text), (set(), set()))
    for template in english:
        ids = ids | _templates().get(_skeleton(template), set())
    return english, ids


def _candidate_stat_ids(lines: List[str]) -> tuple:
    """English templates and every stat id tuple the Russian lines could be."""
    whole = _english("\n".join(lines))
    parts = [whole] if whole[0] else [_english(line) for line in lines]
    if not all(english for english, _ in parts):
        return [], set()
    templates = []
    if all(len(english) == 1 for english, _ in parts):
        templates = ["\n".join(next(iter(english)) for english, _ in parts)]
    return templates, _combos([options for _, options in parts])


@lru_cache(maxsize=1)
def _mods_by_stats() -> Dict[tuple, list]:
    index: Dict[tuple, list] = {}
    for mod in (game_data.load_mods() or {}).get("mods", []):
        stats = tuple(s["stat_id"] for s in iter_resolved_stats(mod))
        index.setdefault((stats, mod.get("generation_type_name")), []).append(mod)
    return index


def _match_russian(mod: Dict[str, Any], properties: Dict[str, str]) -> Optional[Dict[str, Any]]:
    """Russian affix names are not in the data, so match by wording + rolls.

    The wording gives the possible stat id tuples; when it fits several (local
    vs global), the affix type and printed roll ranges must single out one mod.
    """
    templates, candidates = _candidate_stat_ids(mod["lines"])
    mod["text_en"] = templates[0] if templates else None
    candidates = _pick_local(candidates, properties)
    wanted = [sorted(abs(v) for v in r) for r in mod["ranges"] if r[0] != r[1]]
    hits = []
    if wanted and mod["type"] in ("prefix", "suffix"):
        for stat_ids in candidates:
            for data_mod in _mods_by_stats().get((stat_ids, mod["type"].upper()), []):
                stats = iter_resolved_stats(data_mod)
                have = [sorted((abs(s["min_value"]), abs(s["max_value"]))) for s in stats]
                if all(w in have for w in wanted):
                    hits.append((data_mod["mod_id"], list(stat_ids)))
    if len(hits) == 1:
        return {"mod_id": hits[0][0], "stat_ids": hits[0][1]}
    if len(candidates) == 1 and not hits:
        return {"mod_id": None, "stat_ids": list(next(iter(candidates)))}
    return None
