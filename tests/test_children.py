"""Tests for child management tools (real huckleberry-api over the in-memory Firestore)."""

import pytest

from huckleberry_mcp.tools import children
from tests.conftest import CHILD, OTHER_CHILD


async def test_list_children_uses_child_doc_name_and_falls_back_to_nickname(api):
    result = await children.list_children()
    assert result == [
        {"uid": CHILD, "name": "Alice", "birth_date": "2025-06-01"},
        {"uid": OTHER_CHILD, "name": "Ben", "birth_date": None},
    ]


async def test_get_child_name(api):
    assert await children.get_child_name(CHILD) == "Alice"
    assert await children.get_child_name("nope") is None


async def test_validate_child_uid(api):
    assert await children.validate_child_uid(CHILD) is True
    with pytest.raises(ValueError, match="Invalid child_uid 'nope'"):
        await children.validate_child_uid("nope")


async def test_list_children_missing_user_doc(api, db):
    db.docs.pop("users/user1")
    with pytest.raises(Exception, match="User profile not found"):
        await children.list_children()
