"""Server-level checks: every tool registers and calls through the MCP layer."""

import pytest
from fastmcp import Client

from huckleberry_mcp.server import mcp
from tests.conftest import CHILD

EXPECTED_TOOLS = {
    # children / status
    "list_children", "get_child_name", "get_active_timers",
    # sleep
    "log_sleep", "start_sleep", "pause_sleep", "resume_sleep", "complete_sleep",
    "cancel_sleep", "get_sleep_history",
    # feeding
    "log_bottle_feeding", "log_breastfeeding", "start_breastfeeding", "pause_feeding",
    "resume_feeding", "switch_feeding_side", "complete_feeding", "cancel_feeding",
    "get_feeding_history", "search_solid_foods", "log_solids",
    # pump
    "log_pump", "start_pump", "pause_pump", "resume_pump", "complete_pump", "cancel_pump",
    "get_pump_history",
    # diaper
    "log_diaper", "log_potty", "get_diaper_history",
    # growth / health
    "log_growth", "get_latest_growth", "get_growth_history", "log_temperature",
    "list_medicines", "log_medicine", "get_health_history",
    # activity
    "log_activity", "start_activity", "pause_activity", "resume_activity",
    "complete_activity", "cancel_activity", "switch_activity", "get_activity_history",
    # maintenance
    "repair_growth_units",
}


async def test_all_tools_registered():
    tools = await mcp.get_tools()
    assert set(tools) == EXPECTED_TOOLS


async def test_tools_have_descriptions():
    for name, tool in (await mcp.get_tools()).items():
        assert tool.description and len(tool.description) > 20, name


async def test_call_through_mcp_client(api, db):
    async with Client(mcp) as client:
        listed = await client.call_tool("list_children", {})
        assert listed.structured_content["result"][0]["uid"] == CHILD

        await client.call_tool("log_diaper", {"child_uid": CHILD, "mode": "pee"})
        assert len(db.subcollection(f"diaper/{CHILD}/intervals")) == 1

        await client.call_tool("log_solids", {
            "child_uid": CHILD, "foods": ["Kiwi"], "create_missing_foods": True,
        })
        assert len(db.subcollection(f"feed/{CHILD}/intervals")) == 1


async def test_errors_surface_through_mcp_client(api):
    async with Client(mcp) as client:
        with pytest.raises(Exception, match="no active sleep session"):
            await client.call_tool("pause_sleep", {"child_uid": CHILD})
