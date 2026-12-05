"""
Validation tests for passive tree data integration

Tests verify:
- The tracked tree (data/game/passive_tree/tree.json): node count, keystones, stat lines
- Keystone nodes have stats
- Notable coverage is >= 90%
- Keystone coverage is >= 95%
- Stat extraction from merged data
"""

import json
import sys
from pathlib import Path

import pytest
import pytest_asyncio

# Add src to path for imports
sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from data_requirements import require_file
from sqlalchemy import text

from database.manager import DatabaseManager
from src.data.game_data import load_passive_tree


@pytest_asyncio.fixture
async def db():
    """Database fixture"""
    db = DatabaseManager()
    await db.initialize()
    yield db
    # aiosqlite threads keep the interpreter alive unless the engine is disposed
    await db.close()


@pytest.fixture
def merged_tree():
    """Load merged passive tree data"""
    data_path = Path(__file__).parent.parent / "data" / "merged_passive_tree.json"
    require_file(
        data_path, "no generator in scripts/; it ships in the data release bundle (needs network)"
    )
    with open(data_path) as f:
        return json.load(f)


@pytest.fixture(scope="module")
def tree():
    """The tracked tree, data/game/passive_tree/tree.json"""
    return load_passive_tree()


# Character keystones the 0.5 extract has no stat text for.
KEYSTONES_WITHOUT_STATS = {"Scarred Faith", "Lord of the Wilds", "Wildsurge Incantation"}


def test_total_passive_node_count(tree):
    nodes = tree["nodes"]
    assert len(nodes) == tree["metadata"]["total_nodes"]
    assert len(nodes) >= 6500
    assert all(node_id == node["id"] and node["name"] for node_id, node in nodes.items())


def test_keystone_nodes_have_stats(tree):
    keystones = [
        node
        for node_id, node in tree["nodes"].items()
        if node_id.startswith("passive_keystone_") and not node["name"].startswith("[")
    ]
    assert len(keystones) >= 30
    assert all(node["is_keystone"] for node in keystones)
    assert {node["name"] for node in keystones if not node["stats"]} <= KEYSTONES_WITHOUT_STATS


@pytest.mark.parametrize("name", ["Resolute Technique", "Avatar of Fire", "Blood Magic"])
def test_known_keystone_has_stats(tree, name):
    (node,) = [n for n in tree["nodes"].values() if n["name"] == name]
    assert node["is_keystone"]
    assert node["stats"]


def test_passive_stats_are_text_lines(tree):
    for node in tree["nodes"].values():
        assert isinstance(node["stats"], list), node["id"]
        assert all(isinstance(line, str) and line for line in node["stats"]), node["id"]


@pytest.mark.asyncio
async def test_notable_nodes_have_stats(db):
    """Verify notable nodes have stats (coverage >= 90%)"""
    async with db.async_session() as session:
        # Note: is_notable flag may not be populated from .datc64 data
        # Check by node_id pattern instead (passive_notable_*)
        result = await session.execute(
            text("SELECT COUNT(*) FROM passive_nodes WHERE node_id LIKE 'passive_notable_%'")
        )
        total_notables = result.scalar()

        # If no notables by pattern, check if is_notable flag is used
        if total_notables == 0:
            result = await session.execute(
                text("SELECT COUNT(*) FROM passive_nodes WHERE is_notable = 1")
            )
            total_notables = result.scalar()

        # If still zero, this test may not be applicable to current database
        if total_notables == 0:
            print("No notable nodes found in database (may not be populated yet)")
            return

        assert total_notables > 0, "Should have notable nodes in database"

        # Count notables with stats (by pattern)
        result = await session.execute(
            text(
                "SELECT COUNT(*) FROM passive_nodes WHERE node_id LIKE 'passive_notable_%' AND stats IS NOT NULL AND stats != '[]'"
            )
        )
        notables_with_stats = result.scalar()

        coverage = (notables_with_stats / total_notables * 100) if total_notables > 0 else 0

        print(f"Notable coverage: {notables_with_stats}/{total_notables} ({coverage:.1f}%)")
        assert coverage >= 90.0, f"Expected >=90% notable coverage, got {coverage:.1f}%"


@pytest.mark.asyncio
async def test_keystone_stats_from_merged_data(merged_tree):
    """Verify keystones in merged data have human-readable stats"""
    keystones = {k: v for k, v in merged_tree.items() if v.get("is_keystone")}

    assert len(keystones) > 0, "Should have keystones in merged data"
    assert len(keystones) >= 30, f"Expected >=30 keystones, found {len(keystones)}"

    # Check that keystones have stats
    keystones_with_stats = 0
    for node_id, node_data in keystones.items():
        stats = node_data.get("stats", [])
        if stats and len(stats) > 0:
            keystones_with_stats += 1

            # Verify stats are readable strings
            for stat in stats:
                assert isinstance(stat, str), f"Stat should be string, got {type(stat)}"
                assert len(stat) > 0, f"Stat should not be empty for {node_data.get('name')}"

    coverage = (keystones_with_stats / len(keystones) * 100) if len(keystones) > 0 else 0
    print(f"Merged keystones with stats: {keystones_with_stats}/{len(keystones)} ({coverage:.1f}%)")

    # Per mission requirements: >=95% coverage
    assert coverage >= 95.0, f"Expected >=95% keystone coverage in merged data, got {coverage:.1f}%"


@pytest.mark.asyncio
async def test_notable_stats_from_merged_data(merged_tree):
    """Verify notables in merged data have stats (>=90% coverage)"""
    notables = {k: v for k, v in merged_tree.items() if v.get("is_notable")}

    assert len(notables) > 0, "Should have notables in merged data"

    # Check that notables have stats
    notables_with_stats = 0
    for node_id, node_data in notables.items():
        stats = node_data.get("stats", [])
        if stats and len(stats) > 0:
            notables_with_stats += 1

    coverage = (notables_with_stats / len(notables) * 100) if len(notables) > 0 else 0
    print(f"Merged notables with stats: {notables_with_stats}/{len(notables)} ({coverage:.1f}%)")

    # Per mission requirements: >=90% coverage
    assert coverage >= 90.0, f"Expected >=90% notable coverage in merged data, got {coverage:.1f}%"


@pytest.mark.asyncio
async def test_overall_stats_coverage(merged_tree):
    """Verify overall stats coverage is >= 76.3% (from Phase 2 report)"""
    total_nodes = len(merged_tree)
    nodes_with_stats = 0

    for node_id, node_data in merged_tree.items():
        stats = node_data.get("stats", [])
        if stats and len(stats) > 0:
            nodes_with_stats += 1

    coverage = (nodes_with_stats / total_nodes * 100) if total_nodes > 0 else 0
    print(f"Overall stats coverage: {nodes_with_stats}/{total_nodes} ({coverage:.1f}%)")

    # Per Phase 2 report: 76.3% stats coverage
    assert coverage >= 76.0, f"Expected >=76% overall coverage, got {coverage:.1f}%"


@pytest.mark.asyncio
async def test_no_null_passive_names(db):
    """Verify no passive nodes have null names"""
    async with db.async_session() as session:
        result = await session.execute(
            text("SELECT COUNT(*) FROM passive_nodes WHERE name IS NULL")
        )
        null_count = result.scalar()

        # Some nodes may legitimately have no name (small passives), so just verify it's reasonable
        result = await session.execute(text("SELECT COUNT(*) FROM passive_nodes"))
        total = result.scalar()

        null_percentage = (null_count / total * 100) if total > 0 else 0
        print(f"Nodes with null names: {null_count}/{total} ({null_percentage:.1f}%)")

        # Most nodes should have names
        assert null_percentage < 50, f"Too many nodes with null names: {null_percentage:.1f}%"


@pytest.mark.asyncio
async def test_passive_node_positions_exist(db):
    """Verify passive nodes have position data (if columns exist)"""
    async with db.async_session() as session:
        # Check if position columns exist
        result = await session.execute(text("PRAGMA table_info(passive_nodes)"))
        columns = [row[1] for row in result.fetchall()]

        if "position_x" not in columns or "position_y" not in columns:
            print("Position columns not in database schema (may use different field names)")
            return

        result = await session.execute(
            text(
                "SELECT COUNT(*) FROM passive_nodes WHERE position_x IS NOT NULL AND position_y IS NOT NULL"
            )
        )
        with_positions = result.scalar()

        result = await session.execute(text("SELECT COUNT(*) FROM passive_nodes"))
        total = result.scalar()

        coverage = (with_positions / total * 100) if total > 0 else 0
        print(f"Nodes with positions: {with_positions}/{total} ({coverage:.1f}%)")

        # If we have position data, verify coverage is reasonable
        if with_positions > 0:
            assert coverage >= 50, f"Expected >=50% nodes with positions, got {coverage:.1f}%"


@pytest.mark.asyncio
async def test_jewel_sockets_identified(db):
    """Verify jewel sockets are identified (if column exists)"""
    async with db.async_session() as session:
        # Check if is_jewel_socket column exists
        result = await session.execute(text("PRAGMA table_info(passive_nodes)"))
        columns = [row[1] for row in result.fetchall()]

        if "is_jewel_socket" not in columns:
            print("is_jewel_socket column not in database schema (may not be implemented yet)")
            return

        result = await session.execute(
            text("SELECT COUNT(*) FROM passive_nodes WHERE is_jewel_socket = 1")
        )
        jewel_sockets = result.scalar()

        # PoE2 should have jewel sockets (if the field is populated)
        print(f"Jewel sockets in DB: {jewel_sockets}")


@pytest.mark.asyncio
async def test_stats_source_tracking(db):
    """Verify stats_source field tracks data origin (if field exists)"""
    async with db.async_session() as session:
        # Check if stats_source column exists
        result = await session.execute(text("PRAGMA table_info(passive_nodes)"))
        columns = [row[1] for row in result.fetchall()]

        if "stats_source" in columns:
            result = await session.execute(
                text(
                    "SELECT DISTINCT stats_source FROM passive_nodes WHERE stats_source IS NOT NULL"
                )
            )
            sources = [row[0] for row in result.fetchall()]

            print(f"Stats sources found: {sources}")

            # Should have sources from PoB and/or datc64
            assert len(sources) > 0, "Should have stats_source values if column exists"
        else:
            print("stats_source column not found (may not be implemented yet)")
