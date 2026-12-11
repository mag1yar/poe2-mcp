"""Headless PoB runner: JSON protocol units, plus a live run when PoB2 exists."""

import json
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from src.pob import headless
from src.pob.headless import PobError, PobHeadless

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
    with pytest.raises(PobError, match="non-JSON"):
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


def test_call_without_start_raises():
    with pytest.raises(PobError, match="not running"):
        PobHeadless().call("ping")


_HAVE_POB = (headless.pob_path() / "src" / "HeadlessWrapper.lua").is_file()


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
    assert pob.call("ping")["pong"] is True
