"""Suite-wide hooks: keep the default run offline and the HTTP layer state per test."""

import os

import pytest

from src.api import http_client


def pytest_collection_modifyitems(config, items):
    # Tests marked `network` hit real poe.ninja / pathofexile.com from the
    # developer's IP. Run them only on purpose: POE2_MCP_NETWORK_TESTS=1.
    if os.environ.get("POE2_MCP_NETWORK_TESTS") == "1":
        return
    skip = pytest.mark.skip(reason="network test; set POE2_MCP_NETWORK_TESTS=1 to run")
    for item in items:
        if "network" in item.keywords:
            item.add_marker(skip)


@pytest.fixture(autouse=True)
def _reset_http_hosts():
    """Per-host limiter/breaker state is process-global; don't leak it between tests."""
    http_client._HOSTS.clear()
    yield
    http_client._HOSTS.clear()
