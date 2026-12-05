"""Fetch Craft of Exile PoE2 mod weights and match them to our mod ids (one-off, per patch).

    python scripts/fetch_coe_weights.py                 # find ?v= on the PoE2 page, fetch, build
    python scripts/fetch_coe_weights.py --v 1781640702  # skip the page request
    python scripts/fetch_coe_weights.py --offline       # rebuild from the cached raw file

Requests (via src/api/http_client): the PoE2 page (only without --v) and
json/poe2/main/poec_data.json?v=<v>. The raw file is cached in
data/extracted/coe/ (git-ignored, keyed by ?v=) and never committed.

Output: data/game/mods/coe_weights.json -- {source, url, version, fetched_at,
estimated: true, note, weights: {mod_id: weight}, unmatched: {reason: [coe tier]}}.
The weights are a community estimate (Krakenbul / Prohibited Library), not game
data; the game files only hold 0/1 spawn weights (kept in the mods dump).
"""

import argparse
import asyncio
import json
import re
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.api.http_client import make_client  # noqa: E402
from src.data.repoe_adapter import spawn_weight  # noqa: E402
from src.mod_data import load_crafting_data  # noqa: E402

SITE = "https://www.craftofexile.com/"
DATA_PATH = "json/poe2/main/poec_data.json"
CACHE_DIR = ROOT / "data" / "extracted" / "coe"
OUT = ROOT / "data" / "game" / "mods" / "coe_weights.json"
V_RE = re.compile(re.escape(DATA_PATH) + r"\?v=(\d+)")


async def _get(url: str) -> bytes:
    async with make_client(timeout=120, follow_redirects=True) as client:
        r = await client.get(url)
        r.raise_for_status()
        return r.content


def fetch(version: str | None, offline: bool) -> tuple[str, str, dict]:
    """(version, fetched_at, poecd) -- from the cache when it has that version."""
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    if offline:
        cached = sorted(CACHE_DIR.glob("poec_data.*.json"))
        if not cached:
            raise SystemExit("--offline: nothing cached in data/extracted/coe/")
        path = cached[-1] if version is None else CACHE_DIR / f"poec_data.{version}.json"
    else:
        if version is None:
            page = asyncio.run(_get(SITE + "?game=poe2")).decode("utf-8", "replace")
            m = V_RE.search(page)
            if not m:
                raise SystemExit(f"{DATA_PATH}?v=... not found on the PoE2 page")
            version = m.group(1)
        path = CACHE_DIR / f"poec_data.{version}.json"
        if not path.exists():
            path.write_bytes(asyncio.run(_get(f"{SITE}{DATA_PATH}?v={version}")))
    version = path.name.split(".")[1]
    fetched_at = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
    text = path.read_text(encoding="utf-8")
    # The file is a JS assignment `poecd={...}`, not plain JSON.
    return version, fetched_at.strftime("%Y-%m-%d"), json.loads(text[text.index("=") + 1 :])


def _ranges(values) -> tuple:
    """CoE nvalues ([[a,b],c,...]) or our stats -> sorted ((min, max), ...)."""
    return tuple(sorted(tuple(v) if isinstance(v, list) else (v, v) for v in values))


def match(poecd: dict, mods: dict, our_bases: dict) -> tuple[dict, dict, dict]:
    """Match CoE tiers to our mod ids.

    A CoE tier (modifier, base, ilvl, nvalues) is looked up by affix kind, mod
    groups and level requirement. Candidates that cannot spawn on that CoE base
    (our 0/1 spawn weights on its base items) are dropped; if several remain, the
    stat ranges must also be equal. Still several: "ambiguous", no weight. One
    candidate whose ranges differ (CoE shows some stats scaled, e.g. per second)
    is kept if the numbers agree up to sign, scale and rounding (_close). Only the "Base" mod group (normal prefixes/suffixes) is
    used; essence/desecrated tiers are left out.
    Returns (weights {mod_id: {coe_base_id: weight}}, bases {base item name:
    coe_base_id}, stats {reason: count of CoE tiers}).
    """
    index = defaultdict(list)  # (kind, groups, ilvl) -> [mod]
    for mod in mods.values():
        kind = mod.get("generation_type_name")
        if kind in ("PREFIX", "SUFFIX") and "groups" in mod:
            index[(kind, frozenset(mod["groups"]), mod.get("level_requirement", 0))].append(mod)
    base_tags = defaultdict(list)  # coe_base_id -> [tags of our base items]
    for b in poecd["bitems"]["seq"]:
        ours = our_bases.get(b["name_bitem"].lower())
        if ours:
            base_tags[b["id_base"]].append(ours["tags"])

    def spawns(mod: dict, base_id: str) -> bool:
        tags = base_tags.get(base_id)
        if not tags or "spawn_weights" not in mod:
            return True  # nothing to check against
        return any(spawn_weight(mod["spawn_weights"], t) > 0 for t in tags)

    weights: dict = defaultdict(dict)
    stats: dict = defaultdict(int)
    conflicts: set = set()
    for m in poecd["modifiers"]["seq"]:
        if m["affix"] not in ("prefix", "suffix") or m["id_mgroup"] != "1":
            continue
        groups = frozenset(json.loads(m["modgroups"] or "[]"))
        for base_id, tiers in poecd["tiers"].get(m["id_modifier"], {}).items():
            for t in tiers:
                found = index.get((m["affix"].upper(), groups, int(t["ilvl"])), [])
                found = [c for c in found if spawns(c, base_id)]
                coe = _ranges(json.loads(t["nvalues"]))
                same = [c for c in found if _ranges(_stat_ranges(c)) == coe]
                if len(found) > 1:
                    found = same
                if len(found) != 1:
                    stats["ambiguous: several mod ids" if found else "no mod id"] += 1
                    continue
                if not same and not _close(_ranges(_stat_ranges(found[0])), coe):
                    stats["ranges differ"] += 1
                    continue
                stats["matched" if same else "matched, ranges scaled or rounded"] += 1
                w, old = int(t["weighting"]), weights[found[0]["mod_id"]].get(base_id)
                if old is not None and old != w:
                    conflicts.add((found[0]["mod_id"], base_id))
                weights[found[0]["mod_id"]][base_id] = w
    for mod_id, base_id in conflicts:  # two CoE tiers, two weights: trust neither
        del weights[mod_id][base_id]
        stats["conflict: two CoE weights for one mod id and base"] += 1
    weights = defaultdict(dict, {k: v for k, v in weights.items() if v})
    used = {b for w in weights.values() for b in w}
    bases = {b["name_bitem"]: b["id_base"] for b in poecd["bitems"]["seq"] if b["id_base"] in used}
    return dict(weights), bases, dict(stats)


def _close(ours: tuple, coe: tuple) -> bool:
    """Same numbers up to sign, order, one scale factor (per second vs per minute)
    and 5% (CoE rounding)."""
    a = sorted(abs(x) for r in ours for x in r)
    b = sorted(abs(x) for r in coe for x in r)
    if len(a) != len(b) or not a:
        return a == b
    k = (sum(a) / sum(b)) if sum(b) else 1
    return all(abs(x - y * k) <= 0.05 * max(abs(x), 1e-9) for x, y in zip(a, b))


def _stat_ranges(mod: dict) -> list:
    return [[s["min_value"], s["max_value"]] for s in mod["stats"] if not s.get("is_empty")]


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--v", dest="version", help="poec_data.json ?v= (skips the page request)")
    ap.add_argument("--offline", action="store_true", help="use the cached raw file only")
    args = ap.parse_args()
    version, fetched_at, poecd = fetch(args.version, args.offline)
    data = load_crafting_data(ROOT / "data" / "game")
    if data["craft_source"] is None:
        raise SystemExit("needs mod groups: run scripts/fetch_repoe_data.py first")
    weights, bases, unmatched = match(poecd, data["mods"], data["bases"])
    coe_bases = {b["id_base"]: b["name_base"] for b in poecd["bases"]["seq"]}
    out = {
        "source": "Craft of Exile (craftofexile.com), PoE2 weightings by Krakenbul "
        "and the Prohibited Library Discord",
        "url": f"{SITE}{DATA_PATH}?v={version}",
        "version": version,
        "fetched_at": fetched_at,
        "estimated": True,
        "note": "Community estimate (recombinator tests, trade listings), not game data. "
        "The game files only hold 0/1 spawn weights (see mods.json spawn_weights).",
        "matched_against": data["craft_source"],
        "coe_bases": {b: coe_bases.get(b, "?") for b in sorted(set(bases.values()), key=int)},
        "bases": dict(sorted(bases.items())),
        "weights": dict(sorted(weights.items())),
        "match_stats": unmatched,
    }
    OUT.write_text(json.dumps(out, indent=0, ensure_ascii=False) + "\n", encoding="utf-8")
    pairs = sum(len(w) for w in weights.values())
    print(f"{OUT.relative_to(ROOT)}: {len(weights)} mod ids, {pairs} (mod, base) weights")
    print(f"CoE tiers: {unmatched}")


if __name__ == "__main__":
    main()
