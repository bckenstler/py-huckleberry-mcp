"""Tests for the tool_errors decorator contract."""

import inspect

import pytest
from pydantic import BaseModel

from huckleberry_mcp.tools import sleep
from huckleberry_mcp.tools.errors import tool_errors
from huckleberry_mcp.tools.legacy import REPAIR_HINT
from tests.conftest import CHILD


class _Model(BaseModel):
    x: int


def _validation_error():
    try:
        _Model(x="nope")
    except ValueError as e:
        return e


async def test_value_error_passes_through_unchanged():
    @tool_errors("do thing")
    async def tool(child_uid: str):
        raise ValueError("bad input")

    with pytest.raises(ValueError, match="^bad input$"):
        await tool("c")


async def test_other_errors_are_wrapped_with_action_and_chained():
    cause = RuntimeError("boom")

    @tool_errors("do thing")
    async def tool(child_uid: str):
        raise cause

    with pytest.raises(Exception, match="^Failed to do thing: boom$") as info:
        await tool("c")
    assert info.value.__cause__ is cause


async def test_validation_error_passes_through_without_health():
    @tool_errors("do thing")
    async def tool(child_uid: str):
        raise _validation_error()

    with pytest.raises(ValueError, match="validation error"):
        await tool("c")


async def test_health_validation_error_gets_repair_hint(api):
    @tool_errors("log thing", health=True)
    async def tool(child_uid: str):
        raise ValueError("Input should be 'kg' or 'lbs.oz'") from None

    # A plain ValueError (bad input) still passes through even for health tools
    with pytest.raises(ValueError):
        await tool(CHILD)

    @tool_errors("log thing", health=True)
    async def tool2(child_uid: str):
        try:
            _Model.model_validate({"x": "lbs.oz"})
        except ValueError as e:
            raise e

    with pytest.raises(Exception, match="^Failed to log thing:") as info:
        await tool2(child_uid=CHILD)
    assert not isinstance(info.value, ValueError)


async def test_health_hint_appended_for_legacy_data(api, db):
    db.seed(f"health/{CHILD}", {"prefs": {"lastGrowthEntry": {"weightUnits": "lbs"}}})

    @tool_errors("log thing", health=True)
    async def tool(child_uid: str):
        raise RuntimeError("write failed")

    with pytest.raises(Exception) as info:
        await tool(CHILD)
    assert str(info.value) == "Failed to log thing: write failed" + REPAIR_HINT


def test_signature_and_docs_preserved():
    """FastMCP builds tool schemas from these; the decorator must not hide them."""
    assert "child_uid" in inspect.signature(sleep.start_sleep).parameters
    assert "start_time" in inspect.signature(sleep.start_sleep).parameters
    assert sleep.start_sleep.__doc__.strip().startswith("Begin a sleep tracking session")
    assert sleep.start_sleep.__name__ == "start_sleep"


async def test_real_tool_error_format(api):
    with pytest.raises(Exception, match="^Failed to pause sleep session: Cannot pause sleep: no active sleep session$"):
        await sleep.pause_sleep(CHILD)
