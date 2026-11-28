"""Tests for growth, temperature and medicine tools (real huckleberry-api, in-memory Firestore)."""

import pytest

from huckleberry_mcp.tools import growth, health
from tests.conftest import CHILD

START = "2026-01-10T13:00:00"
JAN10 = 1768068000.0  # START as a Unix timestamp


def _health_rows(db):
    return sorted(db.subcollection(f"health/{CHILD}/data"), key=lambda i: i["start"])


async def test_log_growth_metric(api, db):
    result = await growth.log_growth(CHILD, weight=5.2, height=55, head=37.5, units="metric", timestamp=START)
    assert "weight: 5.2kg" in result["message"]
    [row] = _health_rows(db)
    assert row["mode"] == "growth"
    assert row["weight"] == 5.2 and row["weightUnits"] == "kg"
    assert row["height"] == 55.0 and row["heightUnits"] == "cm"
    assert row["head"] == 37.5 and row["headUnits"] == "hcm"


async def test_log_growth_imperial_stores_app_format(api, db):
    """The app stores imperial weight in decimal pounds and height in decimal FEET."""
    await growth.log_growth(CHILD, weight=11.5, height=24, head=16, timestamp=START)
    [row] = _health_rows(db)
    assert row["weight"] == 11.5 and row["weightUnits"] == "lbs.oz"
    assert row["height"] == 2.0 and row["heightUnits"] == "ft.in"
    assert row["head"] == 16.0 and row["headUnits"] == "hin"

    latest = await growth.get_latest_growth(CHILD)
    assert latest["weight"] == 11.5 and latest["weight_units"] == "lb"
    assert latest["weight_display"] == "11 lb 8 oz"
    assert latest["height"] == 24.0 and latest["height_units"] == "in"
    assert latest["head"] == 16.0 and latest["head_units"] == "in"
    assert latest["timestamp"] == "2026-01-10T13:00:00-05:00"


async def test_reads_app_entered_imperial_growth(api, db):
    """Record shaped exactly like ones the Huckleberry app writes (values from a real account)."""
    db.seed(f"health/{CHILD}/data/1768000000000-abcdefghijklmnopqrst", {
        "mode": "growth", "start": JAN10, "lastUpdated": JAN10, "offset": 300.0,
        "weight": 6.1875, "weightUnits": "lbs.oz",          # 6 lb 3 oz
        "height": 1.5416666666666667, "heightUnits": "ft.in",  # 18.5 in
        "head": 13.2, "headUnits": "hin",
    })
    [entry] = await growth.get_growth_history(CHILD, start_date="2026-01-10", end_date="2026-01-10")
    assert entry["weight_display"] == "6 lb 3 oz"
    assert entry["height"] == 18.5 and entry["height_units"] == "in"
    assert entry["head"] == 13.2 and entry["head_units"] == "in"


async def test_metric_growth_round_trip(api, db):
    await growth.log_growth(CHILD, weight=5.2, height=55, head=37.5, units="metric", timestamp=START)
    latest = await growth.get_latest_growth(CHILD)
    assert (latest["weight"], latest["weight_units"]) == (5.2, "kg")
    assert (latest["height"], latest["height_units"]) == (55.0, "cm")
    assert (latest["head"], latest["head_units"]) == (37.5, "cm")
    assert latest["weight_display"] is None


async def test_latest_growth_none(api):
    assert await growth.get_latest_growth(CHILD) == {"message": "No growth measurements found for this child"}


@pytest.mark.parametrize("kwargs,match", [
    ({}, "At least one measurement"),
    ({"weight": 5, "units": "stone"}, "Invalid units"),
    ({"weight": -1}, "positive"),
])
async def test_log_growth_validation(api, db, kwargs, match):
    with pytest.raises(ValueError, match=match):
        await growth.log_growth(CHILD, **kwargs)
    assert _health_rows(db) == []


async def test_growth_history_excludes_other_health_entries(api, db):
    await growth.log_growth(CHILD, weight=5.0, units="metric", timestamp=START)
    await health.log_temperature(CHILD, 99.1, timestamp="2026-01-10T14:00:00")
    history = await growth.get_growth_history(CHILD, start_date="2026-01-10", end_date="2026-01-10")
    assert len(history) == 1 and history[0]["weight"] == 5.0


async def test_log_temperature(api, db):
    result = await health.log_temperature(CHILD, 38.2, units="c", notes="fussy", timestamp=START)
    assert result["units"] == "C"
    [row] = _health_rows(db)
    assert row["mode"] == "temperature" and row["amount"] == 38.2 and row["units"] == "C"
    assert row["notes"] == "fussy"


async def test_log_temperature_validation(api):
    with pytest.raises(ValueError, match="Invalid units"):
        await health.log_temperature(CHILD, 99, units="K")


async def test_log_medicine_creates_then_reuses_type(api, db):
    first = await health.log_medicine(CHILD, "Vitamin D", amount=1, units="ml", timestamp=START)
    assert first["created_medicine"] is True
    second = await health.log_medicine(CHILD, "vitamin d")
    assert second["created_medicine"] is False and second["medicine_name"] == "Vitamin D"

    assert len(db.subcollection(f"health/{CHILD}/types")) == 1
    medicines = await health.list_medicines(CHILD)
    # A dose without an amount keeps the previously remembered amount (library merge semantics)
    assert medicines == [{"name": "Vitamin D", "last_amount": 1.0, "last_units": "ml"}]

    rows = _health_rows(db)
    assert [r["mode"] for r in rows] == ["medication", "medication"]
    assert rows[0]["amount"] == 1.0 and rows[0]["units"] == "ml"


@pytest.mark.parametrize("kwargs,match", [
    ({"medicine_name": " "}, "must not be empty"),
    ({"medicine_name": "Tylenol", "amount": 2.5}, "units is required"),
    ({"medicine_name": "Tylenol", "amount": 2.5, "units": "mg"}, "Invalid units"),
])
async def test_log_medicine_validation(api, db, kwargs, match):
    with pytest.raises(ValueError, match=match):
        await health.log_medicine(CHILD, **kwargs)
    assert _health_rows(db) == []


async def test_health_history_mixed_and_filtered(api, db):
    await health.log_temperature(CHILD, 100.4, timestamp=START)
    await health.log_medicine(CHILD, "Tylenol", amount=2.5, units="ml", timestamp="2026-01-10T13:05:00")
    await growth.log_growth(CHILD, weight=11, timestamp="2026-01-10T13:10:00")

    history = await health.get_health_history(CHILD, start_date="2026-01-10", end_date="2026-01-10")
    assert [h["type"] for h in history] == ["temperature", "medication", "growth"]
    assert history[0]["temperature"] == 100.4 and history[0]["units"] == "F"
    assert history[1]["medicine_name"] == "Tylenol" and history[1]["amount"] == 2.5

    only_meds = await health.get_health_history(
        CHILD, start_date="2026-01-10", end_date="2026-01-10", entry_type="medication"
    )
    assert [h["type"] for h in only_meds] == ["medication"]

    with pytest.raises(ValueError, match="Invalid entry_type"):
        await health.get_health_history(CHILD, entry_type="vaccines")
