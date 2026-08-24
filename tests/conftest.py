"""Shared pytest fixtures."""

import pytest

from huckleberry_mcp.tools.children import _reset_children_cache


@pytest.fixture(autouse=True)
def clear_children_cache():
    """Clear the cached child list around every test.

    The cache is module-level state, so without this a child list fetched by one
    test would satisfy the next test's lookups and hide a real regression.
    """
    _reset_children_cache()
    yield
    _reset_children_cache()
