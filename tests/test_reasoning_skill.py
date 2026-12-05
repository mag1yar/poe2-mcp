"""skills/poe2-reasoning/SKILL.md must only name tools and parameters the server registers.

In the skill, `tool(param=..., ...)` names a tool call: the tool must be registered and
each param must be in its inputSchema; `param=value` needs a known param. A bare
`snake_case` token must be a tool name, a parameter or in IDS below (internal keys such
as cost_p90 are not shown to the client, so they fail). Any other token (output labels
like `90% done within`) must appear verbatim in src/.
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
ASSIGN = re.compile(r"^([a-z][a-z0-9_]*)=")
# snake_case words the skill may use that are neither tools nor params: an omen id,
# parse_item_text output fields, a row label of craft_profit's table
IDS = {"dextral_exaltation", "unparsed", "match", "mean"}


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
    src = "".join(p.read_text(encoding="utf-8") for p in (ROOT / "src").rglob("*.py"))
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
        elif ASSIGN.match(token):
            if ASSIGN.match(token).group(1) not in params:
                bad.append(f"unknown param {token}")
        elif WORD.match(token):
            if token not in tools.keys() | params | IDS:
                bad.append(f"unknown name {token}")
        elif token not in src:
            bad.append(f"text not in src/: {token}")
    assert not bad, bad
    # the four scenarios rely on these; renaming one must fail here
    assert {"evaluate_item", "simulate_craft", "craft_profit", "market_trend"} <= called
