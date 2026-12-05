"""skills/poe2-reasoning/SKILL.md must only name tools and parameters the server registers.

In the skill, `tool(param=..., ...)` names a tool call: the tool must be registered and
each param must be in its inputSchema. A bare `snake_case` token must be a tool name, a
parameter of some tool, or a quoted string in src/ (output fields like "cost_p90",
currency and omen ids).
"""

import re
import sys
from pathlib import Path

import mcp.types as types
import pytest

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "src"))

from src.mcp_server import PoE2BuildOptimizerMCP  # noqa: E402

SKILL = (ROOT / "skills" / "poe2-reasoning" / "SKILL.md").read_text(encoding="utf-8")
CALL = re.compile(r"^([a-z][a-z0-9_]*)\((.*)\)$")
WORD = re.compile(r"^[a-z][a-z0-9_]*$")


async def _schemas():
    server = PoE2BuildOptimizerMCP()
    handler = server.server.request_handlers[types.ListToolsRequest]
    result = await handler(types.ListToolsRequest(method="tools/list"))
    return {t.name: set(t.inputSchema.get("properties", {})) for t in result.root.tools}


def test_skill_has_frontmatter():
    assert SKILL.startswith("---\nname: poe2-reasoning\ndescription: ")


@pytest.mark.asyncio
async def test_skill_names_match_registered_tools():
    tools = await _schemas()
    params = set().union(*tools.values())
    src_strings = set(
        re.findall(
            r"\"([a-z][a-z0-9_]*)\"",
            "".join(p.read_text(encoding="utf-8") for p in (ROOT / "src").rglob("*.py")),
        )
    )
    called, bad = set(), []
    for token in re.findall(r"`([^`\n]+)`", SKILL):
        call = CALL.match(token)
        if call:
            name, args = call.groups()
            called.add(name)
            if name not in tools:
                bad.append(f"unknown tool {name}")
                continue
            bad += [
                f"{name} has no param {a}"
                for a in re.findall(r"(\w+)=", args)
                if a not in tools[name]
            ]
        elif WORD.match(token) and not ({token} & (tools.keys() | params | src_strings)):
            bad.append(f"unknown name {token}")
    assert not bad, bad
    # the four scenarios rely on these; renaming one must fail here
    assert {"evaluate_item", "simulate_craft", "craft_profit", "market_trend"} <= called
