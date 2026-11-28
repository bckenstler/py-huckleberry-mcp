"""Guard the MCP interface: tool names, parameters, descriptions and output schemas.

MCP clients (and the model) depend on these. Any change must be deliberate:
regenerate with `UPDATE_SNAPSHOTS=1 uv run pytest tests/test_schema_snapshot.py`
and review the diff of tests/snapshots/tool_schemas.json in the PR.
"""

import json
import os
from pathlib import Path

from huckleberry_mcp.server import mcp

SNAPSHOT = Path(__file__).parent / "snapshots" / "tool_schemas.json"


async def _current() -> dict:
    tools = await mcp.get_tools()
    return {
        name: {
            "description": tool.description,
            "parameters": tool.parameters,
            "output_schema": tool.output_schema,
        }
        for name, tool in sorted(tools.items())
    }


async def test_tool_schemas_match_snapshot():
    current = await _current()
    if os.environ.get("UPDATE_SNAPSHOTS"):
        SNAPSHOT.write_text(json.dumps(current, indent=2, sort_keys=True) + "\n")
    expected = json.loads(SNAPSHOT.read_text())

    added, removed = set(current) - set(expected), set(expected) - set(current)
    assert not added and not removed, f"Tools added: {sorted(added)}; removed: {sorted(removed)}"
    changed = [name for name in current if current[name] != expected[name]]
    assert not changed, (
        f"Tool schemas changed: {changed}. If intended, regenerate with "
        "UPDATE_SNAPSHOTS=1 uv run pytest tests/test_schema_snapshot.py"
    )
