"""Trade filters for a parsed rare item (``evaluate_item``).

Rule for the "valuable" mods (simple on purpose):
- only explicit affixes (prefix / suffix / plain-text explicit) that the parser matched
  to game stat ids and that have an ``explicit.*`` trade stat id;
- best tier first (Tier 1 is the top tier; a mod without a tier goes last);
- take every mod of tier 1-2, but at least ``MIN_STATS`` and at most ``MAX_STATS``;
- minimum = ``ROLL_SHARE`` of the rolled value (the trade site compares the average
  for "Adds # to #" mods, so the average of the two numbers is used).

The base type goes into the query only for English text (no Russian -> English base
map exists, see scripts/fetch_trade_categories.py); otherwise the item class narrows
the search to a trade category.
"""

import json
import math
from functools import lru_cache
from typing import Any, Dict, List, Tuple

try:
    from ..parsers.item_text_parser import _TRADE_STATS_RU
except ImportError:
    from src.parsers.item_text_parser import _TRADE_STATS_RU

_CATEGORIES = _TRADE_STATS_RU.with_name("trade_categories.json")

MIN_STATS, MAX_STATS, TOP_TIER = 3, 6, 2
ROLL_SHARE = 0.9
_EXPLICIT = ("prefix", "suffix", "explicit")


@lru_cache(maxsize=1)
def _trade_ids() -> Dict[tuple, str]:
    """{game stat id tuple: explicit trade stat id}."""
    try:
        stats = json.loads(_TRADE_STATS_RU.read_text(encoding="utf-8"))["stats"]
    except (OSError, ValueError, KeyError):
        return {}
    index: Dict[tuple, str] = {}
    for trade_id, texts in sorted(stats.items()):
        if trade_id.startswith("explicit."):
            for ids in texts.get("ids") or []:
                index.setdefault(tuple(ids), trade_id)
    return index


@lru_cache(maxsize=1)
def _categories() -> Dict[str, Dict[str, str]]:
    try:
        return json.loads(_CATEGORIES.read_text(encoding="utf-8"))["categories"]
    except (OSError, ValueError, KeyError):
        return {}


def _stem(word: str) -> str:
    return word.lower()[: max(3, len(word) - 2)]


def category(item_class: str, language: str):
    """Trade category id of an item class ("Самострелы" -> weapon.crossbow), or None.

    Category labels are singular, item classes plural: words are compared by stem,
    and the match must be the only one.
    """
    words = (item_class or "").lower().split()
    found = [
        cid
        for cid, labels in _categories().items()
        if "." in cid
        and len(label := labels.get(language, "").split()) == len(words)
        and all(w.startswith(_stem(x)) for w, x in zip(words, label))
    ]
    return found[0] if len(found) == 1 else None


def _minimum(values: List[float]):
    if not values:
        return None
    value = sum(values) / len(values) * ROLL_SHARE
    return math.floor(value) if value >= 10 else round(value, 1)


def rare_filters(item: Dict[str, Any]) -> Tuple[Dict[str, Any], List[Dict[str, Any]], List[str]]:
    """(filters for build_search_query, chosen mods, notes on what was left out)."""
    notes: List[str] = []
    usable = []
    for mod in item["mods"]:
        if mod["type"] not in _EXPLICIT:
            continue
        stat_ids = tuple((mod.get("match") or {}).get("stat_ids") or ())
        trade_id = _trade_ids().get(stat_ids)
        if trade_id:
            usable.append((mod, trade_id))
        else:
            notes.append(f"no trade stat for '{mod['text']}'")
    usable.sort(key=lambda pair: pair[0]["tier"] or 99)
    top = sum(1 for mod, _ in usable if mod["tier"] and mod["tier"] <= TOP_TIER)
    chosen = usable[: min(max(top, MIN_STATS), MAX_STATS)]

    filters: Dict[str, Any] = {
        "stats": [{"id": trade_id, "min": _minimum(mod["values"])} for mod, trade_id in chosen]
    }
    if item["language"] == "en" and item.get("base_type"):
        filters["type"] = item["base_type"]
    elif cid := category(item.get("item_class"), item["language"]):
        filters["item_filters"] = {"type_filters": {"filters": {"category": {"option": cid}}}}
        notes.append(
            f"base '{item['base_type']}' has no English name here: searching the whole "
            f"'{item['item_class']}' class ({cid}); set the base on the site to narrow it"
        )
    else:
        notes.append(f"neither the base nor the class '{item.get('item_class')}' is known to trade")
    if item.get("item_level"):
        # ponytail: ilvl >= this item's; drop the filter if it hides too many listings
        filters.setdefault("item_filters", {})["misc_filters"] = {
            "filters": {"ilvl": {"min": item["item_level"]}}
        }
    return filters, [mod for mod, _ in chosen], notes
