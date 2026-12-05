"""Server startup must not update data or code unless explicitly enabled."""

import subprocess

import pytest

import launch
from src import launcher_helpers
from src.data import data_distributor
from src.data import update_manager as um

FLAGS = (
    "POE2_MCP_AUTO_UPDATE",
    "POE2_MCP_DATA_FETCH",
    "POE2_MCP_CODE_UPDATE",
    "POE2_MCP_NO_DATA_FETCH",
    "POE2_MCP_NO_CODE_CHECK",
)


def _run_startup(monkeypatch, env):
    """Run both launcher checks against a fake checkout that is behind main.

    Returns (data fetch count, git subcommands issued).
    """
    for var in FLAGS:
        monkeypatch.delenv(var, raising=False)
    for var, value in env.items():
        monkeypatch.setenv(var, value)

    fetches = []
    monkeypatch.setattr(
        data_distributor, "ensure_data_current", lambda: fetches.append(1) or (True, "ok")
    )

    git_calls = []

    def fake_run(cmd, **kwargs):
        args = cmd[3:] if cmd[1] == "-C" else cmd[1:]
        git_calls.append(args[0])
        out = {
            "--abbrev-ref": "main",
            "HEAD": "aaa",
            "origin/main": "bbb",
        }.get(args[1] if len(args) > 1 else "", "")
        if args[0] == "rev-list":
            out = "1"
        return subprocess.CompletedProcess(cmd, 0, stdout=out)

    monkeypatch.setattr(launcher_helpers.shutil, "which", lambda name: "git")
    monkeypatch.setattr(launcher_helpers.subprocess, "run", fake_run)

    launch.check_code_freshness()
    launch.check_data_freshness()
    return len(fetches), set(git_calls)


@pytest.mark.parametrize(
    "env, data, code",
    [
        ({}, False, False),
        ({"POE2_MCP_DATA_FETCH": "0", "POE2_MCP_CODE_UPDATE": "0"}, False, False),
        ({"POE2_MCP_AUTO_UPDATE": "1"}, False, False),  # retired flag does nothing
        ({"POE2_MCP_DATA_FETCH": "1"}, True, False),
        ({"POE2_MCP_CODE_UPDATE": "1"}, False, True),
    ],
)
def test_each_startup_update_has_its_own_flag(monkeypatch, env, data, code):
    fetches, git_calls = _run_startup(monkeypatch, env)

    assert fetches == int(data)
    assert ("fetch" in git_calls) is code
    assert ("merge" in git_calls) is code
    if not code:
        assert git_calls <= {"rev-parse", "rev-list"}  # read-only
    assert um.consent_mode("data") == ("auto" if data else "notify")
    assert um.consent_mode("code") == ("auto" if code else "notify")


def test_retired_auto_update_flag_warns(monkeypatch):
    warnings = []
    monkeypatch.setattr(launch, "print_warning", warnings.append)
    _run_startup(monkeypatch, {"POE2_MCP_AUTO_UPDATE": "1"})
    assert any("POE2_MCP_AUTO_UPDATE" in w for w in warnings)
