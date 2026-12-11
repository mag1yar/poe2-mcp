"""Headless PoB runner: JSON protocol units, plus a live run when PoB2 exists."""

import base64
import json
import os
import subprocess
import sys
import xml.etree.ElementTree as ET
import zlib
from pathlib import Path

import pytest

from src.pob import headless
from src.pob.headless import PobError, PobHeadless, PobProtocolError

FIXTURE = Path(__file__).parent / "fixtures" / "pob2_headless_build.xml"


def test_encode_request_is_one_json_line():
    line = headless.encode_request(7, "load_xml", {"xml": "<a>\n</a>"})
    assert line.endswith("\n") and line.count("\n") == 1
    assert json.loads(line) == {"id": 7, "cmd": "load_xml", "params": {"xml": "<a>\n</a>"}}
    assert json.loads(headless.encode_request(1, "ping", None))["params"] == {}


def test_decode_response_ok_and_errors():
    assert headless.decode_response('{"id": 3, "ok": true, "result": {"x": 1}}\r\n', 3) == {"x": 1}
    with pytest.raises(PobError, match="unclosed element"):
        headless.decode_response('{"id": 3, "ok": false, "error": "unclosed element"}', 3)
    with pytest.raises(PobError, match="does not match"):
        headless.decode_response('{"id": 4, "ok": true}', 3)
    with pytest.raises(PobProtocolError, match="non-JSON"):
        headless.decode_response("Loading main script...", 3)
    with pytest.raises(PobError, match="malformed"):
        headless.decode_response("[1, 2]", 3)


def _fake_runtime(folder: Path) -> Path:
    folder.mkdir(parents=True)
    for dll in headless.RUNTIME_DLLS:
        (folder / dll).write_bytes(b"")
    return folder


def test_runtime_path_prefers_checkout_then_installed(tmp_path, monkeypatch):
    monkeypatch.delenv("POB2_RUNTIME", raising=False)
    installed = _fake_runtime(tmp_path / "installed")
    monkeypatch.setattr(headless, "INSTALLED_POB2", installed)
    root = tmp_path / "pob"
    assert headless.runtime_path(root) == installed
    _fake_runtime(root / "runtime")
    assert headless.runtime_path(root) == root / "runtime"
    monkeypatch.setenv("POB2_RUNTIME", str(tmp_path / "custom"))
    assert headless.runtime_path(root) == tmp_path / "custom"


def test_check_paths_names_missing_file(tmp_path):
    with pytest.raises(PobError, match="HeadlessWrapper.lua.*POB2_PATH"):
        headless.check_paths(tmp_path, tmp_path)
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "HeadlessWrapper.lua").write_text("")
    with pytest.raises(PobError, match="lua51.dll.*POB2_RUNTIME"):
        headless.check_paths(tmp_path, tmp_path / "runtime")


def test_pob_path_requires_env(monkeypatch):
    monkeypatch.delenv("POB2_PATH", raising=False)
    with pytest.raises(PobError, match="POB2_PATH is not set"):
        headless.pob_path()


def test_call_without_start_raises(tmp_path):
    with pytest.raises(PobError, match="not running"):
        PobHeadless(tmp_path, tmp_path).call("ping")


_REAL_POPEN = subprocess.Popen


def _fake_child(code):
    return _REAL_POPEN(
        [sys.executable, "-c", code],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )


def test_protocol_error_kills_child(tmp_path):
    p = PobHeadless(tmp_path, tmp_path)
    p.proc = child = _fake_child("print('not json', flush=True); import time; time.sleep(30)")
    with pytest.raises(PobProtocolError):
        p.call("ping", timeout=10)
    assert p.proc is None and child.poll() is not None


def test_bad_hello_kills_child(tmp_path, monkeypatch):
    spawned = []
    monkeypatch.setattr(headless, "check_paths", lambda *a: None)
    monkeypatch.setattr(
        headless.subprocess,
        "Popen",
        lambda *a, **k: spawned.append(
            _fake_child(
                'print(\'{"id": 0, "ok": false, "error": "boom"}\', flush=True);'
                "import time; time.sleep(30)"
            )
        )
        or spawned[-1],
    )
    p = PobHeadless(tmp_path, tmp_path)
    with pytest.raises(PobError, match="boom"):
        p.start()
    assert p.proc is None and spawned[0].poll() is not None


def test_dead_child_gives_pob_error(tmp_path):
    p = PobHeadless(tmp_path, tmp_path)
    p.proc = _fake_child("import sys; sys.stdin.close()")
    p.proc.wait(10)
    with pytest.raises(PobError):
        p.call("ping", timeout=10)
    assert p.proc is None


_HAVE_POB = (
    bool(os.environ.get("POB2_PATH"))
    and (headless.pob_path() / "src" / "HeadlessWrapper.lua").is_file()
)


@pytest.fixture(scope="module")
def pob():
    with PobHeadless() as p:
        yield p


@pytest.mark.skipif(not _HAVE_POB, reason="PathOfBuilding-PoE2 not found (set POB2_PATH)")
def test_live_build_matches_player_stat(pob):
    xml = FIXTURE.read_text(encoding="utf-8")
    saved = {e.get("stat"): float(e.get("value")) for e in ET.fromstring(xml).iter("PlayerStat")}
    names = ["CombinedDPS", "Life", "TotalEHP", "FireResist", "ColdResist", "LightningResist"]
    assert pob.load_xml(xml)["loaded"] is True
    got = pob.call("get_stats", {"stats": names})
    for k in names:
        assert got[k] == pytest.approx(saved[k], rel=0.01), k
    assert pob.call("get_calcs")["Life"] == pytest.approx(saved["Life"], rel=0.01)


@pytest.mark.skipif(not _HAVE_POB, reason="PathOfBuilding-PoE2 not found (set POB2_PATH)")
def test_live_errors_are_reported_and_bridge_survives(pob):
    with pytest.raises(PobError, match="unclosed element"):
        pob.load_xml("<PathOfBuilding2><Build")
    with pytest.raises(PobError, match="unknown command"):
        pob.call("no_such_command")
    with pytest.raises(PobError, match="use load_xml"):
        pob.call("load_build", {"code": "eJw"})
    assert pob.call("ping")["pong"] is True


@pytest.mark.skipif(not _HAVE_POB, reason="PathOfBuilding-PoE2 not found (set POB2_PATH)")
def test_live_failed_load_drops_previous_build(pob):
    pob.load_xml(FIXTURE.read_text(encoding="utf-8"))
    assert pob.call("get_stats", {"stats": ["Life"]})["Life"] > 0
    with pytest.raises(PobError, match="rejected"):
        pob.load_xml("<PathOfBuilding2><Build")
    for cmd in ("get_stats", "get_calcs", "save_xml"):
        with pytest.raises(PobError, match="no build loaded"):
            pob.call(cmd, {"stats": ["Life"]})
    assert pob.load_xml(FIXTURE.read_text(encoding="utf-8"))["loaded"] is True


@pytest.mark.skipif(not _HAVE_POB, reason="PathOfBuilding-PoE2 not found (set POB2_PATH)")
def test_live_unsupported_target_version_is_an_error(pob):
    xml = FIXTURE.read_text(encoding="utf-8")
    pob.load_xml(xml)
    old = xml.replace('targetVersion="0_1"', 'targetVersion="0_3"', 1)
    assert old != xml
    with pytest.raises(PobError, match="targetVersion 0_3 is not supported"):
        pob.load_xml(old)
    with pytest.raises(PobError, match="no build loaded"):
        pob.call("get_stats", {"stats": ["Life"]})
    assert pob.load_xml(xml)["loaded"] is True


@pytest.mark.skipif(not _HAVE_POB, reason="PathOfBuilding-PoE2 not found (set POB2_PATH)")
def test_live_inflate_limits(tmp_path, monkeypatch):
    # Test-only copy of the bridge with a handler that calls Inflate directly.
    src = headless.BRIDGE_LUA.read_text(encoding="utf-8")
    probe = (
        "function handlers.inflate(p)\n"
        "\tlocal out, err = Inflate(common.base64.decode(p.b64))\n"
        "\treturn { size = out and #out or -1, err = err }\nend\n"
        "local needsNoBuild"
    )
    bridge = tmp_path / "bridge.lua"
    bridge.write_text(src.replace("local needsNoBuild", probe, 1), encoding="utf-8")
    monkeypatch.setattr(headless, "BRIDGE_LUA", bridge)

    def b64(data):
        return base64.b64encode(data).decode()

    good = zlib.compress(b"x" * 100_000)
    bomb = zlib.compress(b"\0" * (20 * 2**20), 9)
    with PobHeadless() as p:
        p.load_xml(FIXTURE.read_text(encoding="utf-8"))
        assert p.call("inflate", {"b64": b64(good)}) == {"size": 100_000}
        assert "16 MB" in p.call("inflate", {"b64": b64(bomb)})["err"]
        assert "truncated" in p.call("inflate", {"b64": b64(good[:-20])})["err"]
