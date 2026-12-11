"""``pob_calc``: compute a build in headless PoB, optionally before/after changes.

Changes are applied to the build XML in Python before PoB loads it, so every
calculation is a plain ``load_xml`` + ``get_stats`` and the cache key is just
the hash of the final XML.

Changes (all optional)::

    {
      "items":        [{"slot": "Body Armour", "item": "<item text, as PoB/game copies it>"}],
                      # "item": "" empties the slot
      "add_nodes":    [12345],          # passive node ids
      "remove_nodes": [23456],
      "config":       {"enemyIsBoss": "Pinnacle", "conditionLowLife": true}
    }
"""

from __future__ import annotations

import asyncio
import hashlib
import threading
import xml.etree.ElementTree as ET
from collections import OrderedDict
from typing import Any, Callable, Dict, List, Optional

from defusedxml.ElementTree import fromstring as safe_fromstring

from .headless import PobError, PobHeadless, PobTimeout

STATS = [
    "Life",
    "EnergyShield",
    "Mana",
    "Spirit",
    "Armour",
    "Evasion",
    "BlockChance",
    "TotalEHP",
    "FireResist",
    "ColdResist",
    "LightningResist",
    "ChaosResist",
    "CombinedDPS",
    "TotalDPS",
]
CACHE_SIZE = 32
# PoB slot names (ItemSet <Slot name=...>); a typo would add a slot PoB ignores.
SLOTS = {
    "Weapon 1", "Weapon 2", "Weapon 1 Swap", "Weapon 2 Swap", "Weapon 1 Set 3",
    "Weapon 2 Set 3", "Helmet", "Body Armour", "Gloves", "Boots", "Amulet", "Ring 1",
    "Ring 2", "Ring 3", "Belt", "Charm 1", "Charm 2", "Charm 3", "Flask 1", "Flask 2",
    "Arm 1", "Arm 2", "Leg 1", "Leg 2",
}  # fmt: skip


def _active(parent: Optional[ET.Element], tag: str, attr: str) -> Optional[ET.Element]:
    """The child ``tag`` that ``parent[attr]`` points at (by id, else by position)."""
    if parent is None:
        return None
    kids = parent.findall(tag)
    want = parent.get(attr, "1")
    for k in kids:
        if k.get("id") == want:
            return k
    idx = int(want) - 1 if want.isdigit() else 0
    return kids[idx] if 0 <= idx < len(kids) else (kids[0] if kids else None)


def apply_changes(xml: str, changes: Optional[Dict[str, Any]]) -> str:
    """Return the build XML with ``changes`` applied. Raises ValueError on bad input."""
    root = safe_fromstring(xml)
    if not changes:
        return ET.tostring(root, encoding="unicode")
    unknown = set(changes) - {"items", "add_nodes", "remove_nodes", "config"}
    if unknown:
        raise ValueError(f"unknown change keys: {sorted(unknown)}")

    items = changes.get("items") or []
    if items:
        items_el = root.find("Items")
        item_set = _active(items_el, "ItemSet", "activeItemSet")
        if items_el is None or item_set is None:
            raise ValueError("build has no <Items>/<ItemSet> to put items into")
        next_id = max([int(i.get("id", 0)) for i in items_el.findall("Item")] + [0]) + 1
        for ch in items:
            slot, text = ch.get("slot"), ch.get("item")
            if not slot or text is None:
                raise ValueError("each items change needs 'slot' and 'item'")
            if slot not in SLOTS:
                raise ValueError(f"unknown slot {slot!r}; PoB slots: {', '.join(sorted(SLOTS))}")
            item_id = "0"
            if text.strip():
                item_id = str(next_id)
                next_id += 1
                new = ET.Element("Item", id=item_id)
                new.text = "\n" + text.strip() + "\n"
                items_el.insert(list(items_el).index(item_set), new)
            slot_el = next((s for s in item_set.findall("Slot") if s.get("name") == slot), None)
            if slot_el is None:
                slot_el = ET.SubElement(item_set, "Slot", name=slot, itemPbURL="")
            slot_el.set("itemId", item_id)

    add = [str(int(n)) for n in changes.get("add_nodes") or []]
    remove = {str(int(n)) for n in changes.get("remove_nodes") or []}
    if add or remove:
        spec = _active(root.find("Tree"), "Spec", "activeSpec")
        if spec is None:
            raise ValueError("build has no <Tree>/<Spec>")
        nodes = [n for n in (spec.get("nodes") or "").split(",") if n]
        missing = remove - set(nodes)
        if missing:
            raise ValueError(f"remove_nodes not allocated in this build: {sorted(missing)}")
        nodes = [n for n in nodes if n not in remove]
        nodes += [n for n in add if n not in nodes]
        spec.set("nodes", ",".join(nodes))

    config = changes.get("config") or {}
    if config:
        cfg = root.find("Config")
        if cfg is None:
            cfg = ET.SubElement(root, "Config", activeConfigSet="1")
        cset = _active(cfg, "ConfigSet", "activeConfigSet")
        if cset is None:  # older builds keep Inputs directly under <Config>
            cset = cfg
        for name, value in config.items():
            for old in [e for e in cset.findall("Input") if e.get("name") == name]:
                cset.remove(old)
            if value is None:
                continue
            if isinstance(value, bool):
                attrs = {"boolean": "true" if value else "false"}
            elif isinstance(value, (int, float)):
                attrs = {"number": repr(value)}
            else:
                attrs = {"string": str(value)}
            cset.insert(0, ET.Element("Input", name=name, **attrs))

    return ET.tostring(root, encoding="unicode")


def main_skill(xml: str) -> Dict[str, Any]:
    """Main skill name and all skill groups, read from the build XML."""
    root = safe_fromstring(xml)
    build = root.find("Build")
    skills = root.find("Skills")
    sset = _active(skills, "SkillSet", "activeSkillSet")
    holder = sset if sset is not None else skills
    groups_el = holder.findall("Skill") if holder is not None else []
    groups = []
    for g in groups_el:
        gems = [x.get("nameSpec") for x in g.findall("Gem") if x.get("nameSpec")]
        groups.append(", ".join(gems) or g.get("label") or "?")
    main = _int((build.get("mainSocketGroup") if build is not None else None), 1)
    name = None
    if 0 < main <= len(groups_el):
        g = groups_el[main - 1]
        gems = [x for x in g.findall("Gem") if x.get("enabled", "true") == "true"]
        idx = _int(g.get("mainActiveSkill"), 1) - 1
        if gems:
            name = gems[min(max(idx, 0), len(gems) - 1)].get("nameSpec")
    return {"main_skill": name, "main_socket_group": main, "skill_groups": groups}


class PobCalculator:
    """One lazily started headless PoB per server; calls run one at a time."""

    def __init__(self, factory: Callable[[], PobHeadless] = PobHeadless, cache_size=CACHE_SIZE):
        self._factory = factory
        self._pob: Optional[PobHeadless] = None
        self._lock = asyncio.Lock()
        # A cancelled caller releases the asyncio lock while its to_thread worker
        # still talks to PoB: this one keeps the PoB pipe strictly one-at-a-time.
        self._pipe_lock = threading.Lock()
        self._cache: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()
        self._cache_size = cache_size

    def _calc_sync(self, xml: str) -> Dict[str, Any]:
        with self._pipe_lock:
            return self._calc_locked(xml)

    def _calc_locked(self, xml: str) -> Dict[str, Any]:
        for attempt in (1, 2):
            if self._pob is None or self._pob.proc is None:
                self._pob = self._factory().start()
            try:
                self._pob.load_xml(xml)
                return self._pob.call("get_stats", {"stats": STATS})
            except PobTimeout:
                raise  # a build that hangs PoB would hang it again: do not retry
            except PobError:
                # PoB kills a dead/out-of-sync child and drops proc: restart once.
                # A rejected build leaves the process alive: that error is final.
                if attempt == 2 or self._pob.proc is not None:
                    raise
        raise AssertionError("unreachable")

    async def stats(self, xml: str) -> Dict[str, Any]:
        key = hashlib.sha256(xml.encode("utf-8")).hexdigest()
        if key in self._cache:  # no await before the read: safe without the lock
            self._cache.move_to_end(key)
            return self._cache[key]
        async with self._lock:
            if key in self._cache:
                self._cache.move_to_end(key)
                return self._cache[key]
            res = await asyncio.to_thread(self._calc_sync, xml)
            self._cache[key] = res
            if len(self._cache) > self._cache_size:
                self._cache.popitem(last=False)
            return res

    @property
    def version(self) -> Optional[str]:
        return self._pob.version if self._pob else None

    async def calc(self, xml: str, changes: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        base_xml = apply_changes(xml, None)
        before = await self.stats(base_xml)
        out: Dict[str, Any] = {"pob_version": self.version, **main_skill(base_xml)}
        out["stats"] = before
        if changes:
            new_xml = apply_changes(xml, changes)
            after = await self.stats(new_xml)
            out["stats_after"] = after
            out["diff"] = {
                k: {
                    "before": before.get(k),
                    "after": after.get(k),
                    "delta": _delta(before, after, k),
                }
                for k in STATS
                if _changed(before.get(k), after.get(k))
            }
        warn: List[str] = []
        if not before.get("CombinedDPS"):
            warn.append(
                "DPS is 0: the main skill group may be wrong; see skill_groups and set "
                "mainSocketGroup in the build"
            )
        if warn:
            out["warnings"] = warn
        return out

    def close(self) -> None:
        """Server shutdown: kill at once, a calc thread may still own the pipe."""
        if self._pob:
            self._pob._kill()
            self._pob = None


def _int(v: Any, default: int) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def _changed(x: Any, y: Any) -> bool:
    if isinstance(x, (int, float)) and isinstance(y, (int, float)):
        return round(x, 2) != round(y, 2)
    return x != y


def _delta(a: Dict[str, Any], b: Dict[str, Any], k: str) -> Optional[float]:
    x, y = a.get(k), b.get(k)
    if isinstance(x, (int, float)) and isinstance(y, (int, float)):
        return round(y - x, 2)
    return None
