"""Server startup must not download game data unless explicitly enabled."""

import pytest

import launch
from src.data import data_distributor


@pytest.mark.parametrize("value, expected_calls", [(None, 0), ("0", 0), ("1", 1)])
def test_startup_fetch_is_opt_in(monkeypatch, value, expected_calls):
    calls = []
    monkeypatch.setattr(
        data_distributor,
        "ensure_data_current",
        lambda: calls.append(1) or (True, "ok"),
    )
    if value is None:
        monkeypatch.delenv("POE2_MCP_AUTO_UPDATE", raising=False)
    else:
        monkeypatch.setenv("POE2_MCP_AUTO_UPDATE", value)

    launch.check_data_freshness()

    assert len(calls) == expected_calls
