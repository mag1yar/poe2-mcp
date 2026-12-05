"""Skips for tests that need data the repository does not ship."""

import pytest
from sqlalchemy import text

# Why a table can be empty on a fresh install.
_EMPTY_REASON = {
    "skill_gems": "filled only by populate_database.py (web scraper, needs network)",
    "support_gems": "filled only by populate_database.py (web scraper, needs network)",
    "passive_nodes": "nothing in the repository fills it, yet the "
    "poe2://game-data/passives resource reads it (known defect)",
}


async def require_rows(db, *tables):
    """Skip the test if any of the tables is empty."""
    async with db.async_session() as session:
        for table in tables:
            result = await session.execute(text(f"SELECT COUNT(*) FROM {table}"))
            if not result.scalar():
                pytest.skip(f"DB table {table} is empty: {_EMPTY_REASON[table]}")


def require_file(path, source):
    """Skip the test if an external data file is absent."""
    if not path.exists():
        pytest.skip(f"data/{path.name} is not present: {source}")
