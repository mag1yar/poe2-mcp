"""pob_calc: XML changes, process lifecycle (fake PoB), MCP wiring, live PoB run."""

import asyncio
import os
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from src.pob.calc import PobCalculator, apply_changes, main_skill
from src.pob.headless import PobError

FIXTURE = Path(__file__).parent / "fixtures" / "pob2_headless_build.xml"
XML = FIXTURE.read_text(encoding="utf-8")

SHIELD = """Rarity: RARE
Test Bulwark
Rampart Tower Shield
Armour: 300
Item Level: 80
Quality: 0
LevelReq: 0
Implicits: 0
+100 to maximum Life
+40% to Fire Resistance"""


class FakePob:
    """Stands in for PobHeadless: Life = 1000 + number of <Item>s in the XML."""

    starts = 0

    def __init__(self, die_on_load=0, reject=False):
        self.proc = None
        self.version = "0.25.0"
        self.loads = 0
        self.die_on_load = die_on_load
        self.reject = reject
        self.xml = None

    def start(self):
        FakePob.starts += 1
        self.proc = object()
        return self

    def load_xml(self, xml, name="headless"):
        self.loads += 1
        if self.die_on_load:
            self.die_on_load -= 1
            self.proc = None  # what PobHeadless._kill does
            raise PobError("PoB bridge exited (code 1)")
        if self.reject:
            raise PobError("PoB rejected the build: bad")
        self.xml = xml

    def call(self, cmd, params=None, timeout=60.0):
        n = ET.fromstring(self.xml).find("Items").findall("Item")
        return {"Life": 1000 + len(n), "CombinedDPS": 10.0}

    def close(self):
        self.proc = None


def run(coro):
    return asyncio.run(coro)


def test_apply_item_swap_adds_item_and_points_slot():
    out = ET.fromstring(apply_changes(XML, {"items": [{"slot": "Weapon 2", "item": SHIELD}]}))
    items = out.find("Items")
    new = items.findall("Item")[-1]
    assert new.get("id") == "3" and "Test Bulwark" in new.text
    slot = [s for s in items.find("ItemSet").findall("Slot") if s.get("name") == "Weapon 2"]
    assert slot[0].get("itemId") == "3"
    # empty string empties a slot
    out = ET.fromstring(apply_changes(XML, {"items": [{"slot": "Body Armour", "item": ""}]}))
    body = [s for s in out.iter("Slot") if s.get("name") == "Body Armour"][0]
    assert body.get("itemId") == "0"


def test_apply_nodes_and_config():
    out = ET.fromstring(
        apply_changes(
            XML,
            {
                "add_nodes": [111, 222],
                "remove_nodes": [50986],
                "config": {"enemyIsBoss": "Pinnacle", "conditionLowLife": True, "x": 3},
            },
        )
    )
    assert out.find("Tree/Spec").get("nodes") == "111,222"
    inputs = {e.get("name"): e.attrib for e in out.find("Config/ConfigSet").findall("Input")}
    assert inputs["enemyIsBoss"]["string"] == "Pinnacle"
    assert inputs["conditionLowLife"]["boolean"] == "true"
    assert inputs["x"]["number"] == "3"


def test_apply_rejects_bad_changes():
    with pytest.raises(ValueError, match="unknown change keys"):
        apply_changes(XML, {"gems": []})
    with pytest.raises(ValueError, match="not allocated"):
        apply_changes(XML, {"remove_nodes": [1]})
    with pytest.raises(ValueError, match="slot"):
        apply_changes(XML, {"items": [{"item": "x"}]})


def test_main_skill_from_xml():
    info = main_skill(XML)
    assert info["main_skill"] == "Fireball"
    assert info["skill_groups"] == ["Fireball"]


def test_calc_diff_cache_and_single_process():
    FakePob.starts = 0
    fake = FakePob()
    calc = PobCalculator(factory=lambda: fake)
    changes = {"items": [{"slot": "Weapon 2", "item": SHIELD}]}
    res = run(calc.calc(XML, changes))
    assert res["stats"]["Life"] == 1002 and res["stats_after"]["Life"] == 1003
    assert res["diff"] == {"Life": {"before": 1002, "after": 1003, "delta": 1}}
    assert res["pob_version"] == "0.25.0" and res["main_skill"] == "Fireball"
    run(calc.calc(XML, changes))  # both builds cached: PoB not called again
    assert fake.loads == 2 and FakePob.starts == 1


def test_calc_lru_evicts_oldest():
    calc = PobCalculator(factory=FakePob, cache_size=1)
    run(calc.stats(XML))
    run(calc.stats(apply_changes(XML, {"add_nodes": [1]})))
    assert len(calc._cache) == 1
    loads = calc._pob.loads
    run(calc.stats(XML))
    assert calc._pob.loads == loads + 1


def test_calc_restarts_once_after_crash():
    FakePob.starts = 0
    fake = FakePob(die_on_load=1)
    calc = PobCalculator(factory=lambda: fake)
    assert run(calc.stats(XML))["Life"] == 1002
    assert FakePob.starts == 2
    # dies twice in a row: give up with the error
    calc = PobCalculator(factory=lambda: FakePob(die_on_load=2))
    with pytest.raises(PobError, match="exited"):
        run(calc.stats(XML))


def test_calc_rejected_build_is_not_retried():
    FakePob.starts = 0
    calc = PobCalculator(factory=lambda: FakePob(reject=True))
    with pytest.raises(PobError, match="rejected"):
        run(calc.stats(XML))
    assert FakePob.starts == 1


def test_calc_serialises_concurrent_calls():
    active, peak = [0], [0]

    class Slow(FakePob):
        def load_xml(self, xml, name="headless"):
            active[0] += 1
            peak[0] = max(peak[0], active[0])
            import time

            time.sleep(0.05)
            super().load_xml(xml)
            active[0] -= 1

    calc = PobCalculator(factory=Slow)

    async def both():
        await asyncio.gather(calc.stats(XML), calc.stats(apply_changes(XML, {"add_nodes": [5]})))

    run(both())
    assert peak[0] == 1


def test_dps_zero_warns():
    class NoDps(FakePob):
        def call(self, cmd, params=None, timeout=60.0):
            return {"Life": 1, "CombinedDPS": 0}

    res = run(PobCalculator(factory=NoDps).calc(XML))
    assert "warnings" in res and "diff" not in res


@pytest.mark.asyncio
async def test_tool_without_pob2_path_explains(monkeypatch):
    from src.mcp_server import PoE2BuildOptimizerMCP

    monkeypatch.delenv("POB2_PATH", raising=False)
    server = PoE2BuildOptimizerMCP()
    out = await server._handle_pob_calc({"pob_xml": XML})
    assert "POB2_PATH is not set" in out[0].text


@pytest.mark.asyncio
async def test_tool_bad_input_does_not_raise(monkeypatch):
    from src.mcp_server import PoE2BuildOptimizerMCP

    monkeypatch.setenv("POB2_PATH", "C:/nonexistent")
    server = PoE2BuildOptimizerMCP()
    assert "exactly one" in (await server._handle_pob_calc({}))[0].text
    out = await server._handle_pob_calc({"pob_code": "!!!"})
    assert out[0].text.startswith("pob_calc failed")


LIVE = (
    bool(os.environ.get("POB2_PATH"))
    and (Path(os.environ.get("POB2_PATH", "")) / "src" / "HeadlessWrapper.lua").is_file()
)


@pytest.mark.skipif(not LIVE, reason="POB2_PATH not set to a PathOfBuilding-PoE2 checkout")
def test_live_item_swap_changes_numbers():
    calc = PobCalculator()
    try:
        res = run(calc.calc(XML, {"items": [{"slot": "Weapon 2", "item": SHIELD}]}))
    finally:
        calc.close()
    assert res["stats"]["Life"] > 0 and res["pob_version"]
    assert res["diff"]["Life"]["delta"] > 0
    assert res["diff"]["FireResist"]["delta"] > 0


# --- review w17-pobcalc ---


def test_review1_cancelled_call_does_not_overlap_next():
    import threading
    import time

    active, peak, entered = [0], [0], threading.Event()

    class Slow(FakePob):
        def load_xml(self, xml, name="headless"):
            active[0] += 1
            peak[0] = max(peak[0], active[0])
            entered.set()
            time.sleep(0.3)
            super().load_xml(xml)
            active[0] -= 1

    calc = PobCalculator(factory=Slow)

    async def scenario():
        first = asyncio.ensure_future(calc.stats(XML))
        await asyncio.to_thread(entered.wait, 5)
        first.cancel()  # MCP cancel: asyncio lock is released, the thread is not
        await calc.stats(apply_changes(XML, {"add_nodes": [7]}))

    run(scenario())
    assert peak[0] == 1


def test_review2_zip_bomb_code_is_refused():
    import base64
    import zlib

    from src.pob.importer import PoBImporter

    bomb = base64.b64encode(zlib.compress(b"<" + b"a" * (20 * 2**20), 9)).decode()
    with pytest.raises(ValueError, match="expands to more than 16 MB"):
        PoBImporter()._decode_pob_code(bomb)
    ok = base64.b64encode(zlib.compress(XML.encode())).decode()
    assert PoBImporter()._decode_pob_code(ok) == XML


@pytest.mark.asyncio
async def test_review2_oversized_xml_refused_by_tool(monkeypatch):
    from src.mcp_server import PoE2BuildOptimizerMCP

    monkeypatch.setenv("POB2_PATH", "C:/nonexistent")
    server = PoE2BuildOptimizerMCP()
    out = await server._handle_pob_calc({"pob_xml": "<" + "a" * (16 * 2**20 + 1)})
    assert "larger than 16 MB" in out[0].text


def test_review3_timeout_is_not_retried():
    from src.pob.headless import PobTimeout

    FakePob.starts = 0

    class Hangs(FakePob):
        def load_xml(self, xml, name="headless"):
            self.proc = None  # PobHeadless kills the child on timeout
            raise PobTimeout("PoB did not answer within 120s")

    with pytest.raises(PobTimeout):
        run(PobCalculator(factory=Hangs).stats(XML))
    assert FakePob.starts == 1


def test_review4_unknown_slot_refused():
    with pytest.raises(ValueError, match="unknown slot 'Shield'"):
        apply_changes(XML, {"items": [{"slot": "Shield", "item": SHIELD}]})


def test_review5_non_numeric_main_group():
    bad = XML.replace('mainSocketGroup="1"', 'mainSocketGroup="x"')
    assert main_skill(bad)["main_skill"] == "Fireball"


def test_review7_float_noise_not_in_diff():
    class Noise(FakePob):
        def call(self, cmd, params=None, timeout=60.0):
            n = len(ET.fromstring(self.xml).find("Tree/Spec").get("nodes").split(","))
            return {"Life": 1000, "CombinedDPS": 10.0 + n * 1e-9}

    res = run(PobCalculator(factory=Noise).calc(XML, {"add_nodes": [9]}))
    assert res["diff"] == {}


def test_review8_close_kills():
    calc = PobCalculator(factory=FakePob)
    run(calc.stats(XML))
    killed = []
    calc._pob._kill = lambda: killed.append(1)
    calc.close()
    assert killed and calc._pob is None


def test_review9_cache_hit_skips_lock():
    calc = PobCalculator(factory=FakePob)

    async def scenario():
        await calc.stats(XML)
        async with calc._lock:  # a long calc holds the lock
            return await asyncio.wait_for(calc.stats(XML), 1)

    assert run(scenario())["Life"] == 1002
