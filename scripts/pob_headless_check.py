"""Load a PoB2 build XML in headless PoB and compare with its saved PlayerStat.

    POB2_PATH=<PathOfBuilding-PoE2 checkout> python scripts/pob_headless_check.py [build.xml]

Prints DPS, Life, EHP and resistances from headless PoB next to the values
PoB stored in the XML, plus start/load time and child memory. Exit code 1 if
any stat differs by more than 1%.
"""

import ctypes
import sys
import time
import xml.etree.ElementTree as ET
from ctypes import wintypes
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.pob.headless import PobError, PobHeadless  # noqa: E402

STATS = [
    "CombinedDPS",
    "TotalDPS",
    "Life",
    "EnergyShield",
    "TotalEHP",
    "FireResist",
    "ColdResist",
    "LightningResist",
    "ChaosResist",
]
DEFAULT_XML = Path(__file__).resolve().parents[1] / "tests/fixtures/pob2_headless_build.xml"


def saved_stats(xml: str) -> dict:
    root = ET.fromstring(xml)
    return {
        e.get("stat"): float(e.get("value"))
        for e in root.iter("PlayerStat")
        if e.get("stat") in STATS
    }


def rss_mb(pid: int) -> float:
    """Working set of a process in MB (Windows only, 0 elsewhere)."""
    if sys.platform != "win32":
        return 0.0

    class Counters(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD)] + [
            (n, ctypes.c_size_t)
            for n in (
                "PeakWorkingSetSize",
                "WorkingSetSize",
                "QuotaPeakPagedPoolUsage",
                "QuotaPagedPoolUsage",
                "QuotaPeakNonPagedPoolUsage",
                "QuotaNonPagedPoolUsage",
                "PagefileUsage",
                "PeakPagefileUsage",
            )
        ]

    k32 = ctypes.WinDLL("kernel32")
    k32.OpenProcess.restype = wintypes.HANDLE
    h = k32.OpenProcess(0x1000 | 0x0010, False, pid)  # QUERY_LIMITED | VM_READ
    c = Counters(cb=ctypes.sizeof(Counters))
    ok = k32.K32GetProcessMemoryInfo(wintypes.HANDLE(h), ctypes.byref(c), c.cb)
    k32.CloseHandle(wintypes.HANDLE(h))
    return c.PeakWorkingSetSize / 2**20 if ok else 0.0


def main() -> int:
    path = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_XML
    xml = path.read_text(encoding="utf-8")
    expected = saved_stats(xml)
    if not expected:
        print(f"{path}: no PlayerStat in the build, nothing to compare")
        return 1

    t0 = time.perf_counter()
    with PobHeadless() as pob:
        t1 = time.perf_counter()
        info = pob.load_xml(xml, path.stem)
        t2 = time.perf_counter()
        pob.load_xml(xml, path.stem)
        t3 = time.perf_counter()
        got = pob.call("get_stats", {"stats": STATS})
        peak = rss_mb(pob.proc.pid)
        print(f"PoB {pob.version} at {pob.root} (runtime {pob.runtime})")

    worst = 0.0
    print(f"{'stat':<16}{'headless':>14}{'PlayerStat':>14}{'diff %':>9}")
    for k in STATS:
        if k not in expected:
            continue
        a, b = float(got.get(k, 0)), expected[k]
        diff = 0.0 if a == b else abs(a - b) / max(abs(b), 1e-9) * 100
        worst = max(worst, diff)
        print(f"{k:<16}{a:>14.2f}{b:>14.2f}{diff:>9.3f}")
    print(
        f"start {t1 - t0:.2f}s, first load {t2 - t1:.2f}s, reload {t3 - t2:.2f}s, "
        f"Lua heap {info['memory_kb'] / 1024:.0f} MB, peak RSS {peak:.0f} MB"
    )
    print("OK" if worst <= 1.0 else f"FAIL: max diff {worst:.3f}%")
    return 0 if worst <= 1.0 else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except PobError as e:
        print(f"PoB error: {e}")
        sys.exit(1)
