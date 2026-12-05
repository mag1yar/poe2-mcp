"""Trade filters for a parsed rare item (``evaluate_item``).

Rule for the "valuable" mods (simple on purpose):
- only explicit affixes (prefix / suffix / plain-text explicit) that the parser matched
  to game stat ids and that have an ``explicit.*`` trade stat id;
- best tier first (Tier 1 is the top tier; a mod without a tier goes last);
- take every mod of tier 1-2, but at least ``MIN_STATS`` and at most ``MAX_STATS``;
- minimum = ``ROLL_SHARE`` of the rolled value (the trade site compares the average
  for "Adds # to #" mods, so the average of the two numbers is used).
"""

import json
import math
from functools import lru_cache
from typing import Any, Dict, List, Tuple

try:
    from ..parsers.item_text_parser import _TRADE_STATS_RU
except ImportError:
    from src.parsers.item_text_parser import _TRADE_STATS_RU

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
    elif item.get("base_type"):
        notes.append(
            f"base '{item['base_type']}' is not in English: set the base type on the site by hand"
        )
    if item.get("item_level"):
        # ponytail: ilvl >= this item's; drop the filter if it hides too many listings
        filters["item_filters"] = {
            "misc_filters": {"filters": {"ilvl": {"min": item["item_level"]}}}
        }
    return filters, [mod for mod, _ in chosen], notes
