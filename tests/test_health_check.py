"""health_check stays offline: no live character fetch in verbose mode."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from src import mcp_server


@pytest.mark.asyncio
async def test_verbose_health_check_fetches_no_character():
    server = mcp_server.PoE2BuildOptimizerMCP.__new__(mcp_server.PoE2BuildOptimizerMCP)
    for name in (
        "weakness_detector",
        "gear_evaluator",
        "ehp_calculator",
        "spirit_calculator",
        "damage_calculator",
        "trade_api",
    ):
        setattr(server, name, object())
    server.db_manager = None
    server.char_fetcher = MagicMock()

    text = (await server._handle_health_check({"verbose": True}))[0].text

    assert "Supported account formats" in text and "Detailed Diagnostics" in text
    assert server.char_fetcher.method_calls == []
