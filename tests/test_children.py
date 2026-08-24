"""Tests for child management tools."""

import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from huckleberry_mcp.tools.children import list_children, validate_child_uid, get_child_name


@pytest.fixture
def mock_api():
    """Create a mock API instance."""
    api = AsyncMock()
    # get_children is synchronous, not async! Use MagicMock for synchronous methods
    # Field names mirror what the Huckleberry API actually returns; note
    # "birthday", not "birthDate".
    api.get_children = MagicMock(return_value=[
        {"uid": "child1", "name": "Alice", "birthday": "2023-01-15"},
        {"uid": "child2", "name": "Bob", "birthday": "2024-03-20"},
    ])
    return api


@pytest.mark.asyncio
async def test_list_children(mock_api):
    """Test listing children."""
    with patch("huckleberry_mcp.tools.children.get_authenticated_api", return_value=mock_api):
        result = await list_children()

        assert len(result) == 2
        assert result[0]["uid"] == "child1"
        assert result[0]["name"] == "Alice"
        assert result[0]["birth_date"] == "2023-01-15"
        assert result[1]["uid"] == "child2"
        assert result[1]["name"] == "Bob"


@pytest.mark.asyncio
async def test_validate_child_uid_valid(mock_api):
    """Test validating a valid child UID."""
    with patch("huckleberry_mcp.tools.children.get_authenticated_api", return_value=mock_api):
        result = await validate_child_uid("child1")
        assert result is True


@pytest.mark.asyncio
async def test_validate_child_uid_invalid(mock_api):
    """Test validating an invalid child UID."""
    with patch("huckleberry_mcp.tools.children.get_authenticated_api", return_value=mock_api):
        with pytest.raises(ValueError, match="Invalid child_uid"):
            await validate_child_uid("invalid_uid")


@pytest.mark.asyncio
async def test_get_child_name_found(mock_api):
    """Test getting child name when found."""
    with patch("huckleberry_mcp.tools.children.get_authenticated_api", return_value=mock_api):
        result = await get_child_name("child1")
        assert result == "Alice"


@pytest.mark.asyncio
async def test_get_child_name_not_found(mock_api):
    """Test getting child name when not found."""
    with patch("huckleberry_mcp.tools.children.get_authenticated_api", return_value=mock_api):
        result = await get_child_name("invalid_uid")
        assert result is None


@pytest.mark.asyncio
async def test_validate_child_uid_uses_cache(mock_api):
    """Repeated validation should not re-fetch the child list."""
    with patch("huckleberry_mcp.tools.children.get_authenticated_api", return_value=mock_api):
        for _ in range(5):
            assert await validate_child_uid("child1") is True

        # One fetch for the first call; the rest are served from cache.
        assert mock_api.get_children.call_count == 1


@pytest.mark.asyncio
async def test_list_children_always_refreshes(mock_api):
    """list_children is an explicit request for current data, so it refetches."""
    with patch("huckleberry_mcp.tools.children.get_authenticated_api", return_value=mock_api):
        await list_children()
        await list_children()

        assert mock_api.get_children.call_count == 2


@pytest.mark.asyncio
async def test_validate_child_uid_sees_newly_added_child(mock_api):
    """A child added after the cache was filled must not be rejected."""
    with patch("huckleberry_mcp.tools.children.get_authenticated_api", return_value=mock_api):
        # Prime the cache with the original two children.
        assert await validate_child_uid("child1") is True
        assert mock_api.get_children.call_count == 1

        mock_api.get_children.return_value = [
            {"uid": "child1", "name": "Alice", "birthday": "2023-01-15"},
            {"uid": "child2", "name": "Bob", "birthday": "2024-03-20"},
            {"uid": "child3", "name": "Carol", "birthday": "2026-02-01"},
        ]

        # The cached list lacks child3, so validation refreshes rather than failing.
        assert await validate_child_uid("child3") is True
        assert mock_api.get_children.call_count == 2


@pytest.mark.asyncio
async def test_validate_child_uid_invalid_refreshes_once(mock_api):
    """A genuinely invalid uid still raises, after one refresh attempt."""
    with patch("huckleberry_mcp.tools.children.get_authenticated_api", return_value=mock_api):
        await validate_child_uid("child1")
        mock_api.get_children.reset_mock()

        with pytest.raises(ValueError, match="Invalid child_uid"):
            await validate_child_uid("nope")

        assert mock_api.get_children.call_count == 1
