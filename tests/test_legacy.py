"""Tests for repairing growth entries written by pre-0.5 versions of this server."""

import pytest

from huckleberry_mcp.tools import growth, health, legacy
from tests.conftest import CHILD

# Exactly what the previous huckleberry-mcp log_growth wrote for imperial units
LEGACY_ENTRY = {
    "_id": "1768000000000-aaaa", "type": "health", "mode": "growth",
    "start": 1768000000.0, "lastUpdated": 1768000000.0, "offset": 300.0,
    "isNight": False, "multientry_key": None,
    "weight": 11.0, "weightUnits": "lbs", "height": 22.0, "heightUnits": "in",
    "head": 15.0, "headUnits": "hin",
}


@pytest.fixture
def legacy_db(db):
    db.seed(f"health/{CHILD}", {"prefs": {"lastGrowthEntry": LEGACY_ENTRY, "local_timestamp": 1768000000.0}})
    db.seed(f"health/{CHILD}/data/1768000000000-aaaa", LEGACY_ENTRY)
    db.seed(f"health/{CHILD}/data/multi1", {
        "multi": True,
        "data": {"1767000000000-bbbb": {**LEGACY_ENTRY, "start": 1767000000.0}},
    })
    return db


async def test_legacy_data_breaks_health_writes_with_hint(api, legacy_db):
    with pytest.raises(Exception, match="repair_growth_units"):
        await health.log_temperature(CHILD, 99.0)
    with pytest.raises(Exception, match="repair_growth_units"):
        await growth.log_growth(CHILD, weight=12)
    with pytest.raises(Exception, match="repair_growth_units"):
        await growth.get_latest_growth(CHILD)


async def test_dry_run_changes_nothing(api, legacy_db):
    before = dict(legacy_db.docs)
    result = await legacy.repair_growth_units(CHILD)
    assert result["dry_run"] is True
    assert result["entries_found"] == 3 and result["entries_fixed"] == 0
    assert legacy_db.docs == before


async def test_repair_fixes_units_only_and_unblocks_writes(api, legacy_db):
    result = await legacy.repair_growth_units(CHILD, dry_run=False)
    assert result["entries_fixed"] == 3

    last = legacy_db.get(f"health/{CHILD}")["prefs"]["lastGrowthEntry"]
    assert last["weightUnits"] == "lbs.oz" and last["heightUnits"] == "ft.in"
    # Weight was already decimal pounds; height was inches and is now decimal feet
    assert last["weight"] == 11.0 and last["height"] == pytest.approx(22.0 / 12)
    assert last["headUnits"] == "hin" and last["head"] == 15.0
    row = legacy_db.get(f"health/{CHILD}/data/1768000000000-aaaa")
    assert row["weightUnits"] == "lbs.oz" and row["heightUnits"] == "ft.in"
    assert row["height"] == pytest.approx(22.0 / 12)
    multi = legacy_db.get(f"health/{CHILD}/data/multi1")["data"]["1767000000000-bbbb"]
    assert multi["weightUnits"] == "lbs.oz"

    # Everything works again, and a second run is a no-op
    latest = await growth.get_latest_growth(CHILD)
    assert latest["weight"] == 11.0
    assert latest["height"] == pytest.approx(22.0) and latest["height_units"] == "in"
    await health.log_temperature(CHILD, 99.0)
    history = await growth.get_growth_history(CHILD, start_date="2025-12-01", end_date="2026-01-31")
    assert len(history) == 2
    assert (await legacy.repair_growth_units(CHILD, dry_run=False))["entries_found"] == 0


async def test_clean_account_needs_no_repair(api, db):
    await growth.log_growth(CHILD, weight=12)
    result = await legacy.repair_growth_units(CHILD, dry_run=False)
    assert result["entries_found"] == 0
