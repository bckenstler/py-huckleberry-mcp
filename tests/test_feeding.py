"""Tests for feeding tools, exercising the real huckleberry-api against the in-memory Firestore."""

from unittest.mock import AsyncMock

import pytest
from huckleberry_api.firebase_types import FirebaseCuratedFoodDocument

from huckleberry_mcp.tools import feeding
from tests.conftest import CHILD

START = "2026-01-10T13:00:00"  # 18:00 UTC
START_TS = 1768068000


def _timer(db):
    return (db.get(f"feed/{CHILD}") or {}).get("timer")


def _intervals(db):
    return sorted(db.subcollection(f"feed/{CHILD}/intervals"), key=lambda i: i["start"])


# --- bottle -----------------------------------------------------------------

async def test_log_bottle(api, db):
    result = await feeding.log_bottle_feeding(CHILD, 4.5, "Breast Milk", "oz", timestamp=START, notes="pm")
    assert result["timestamp"] == "2026-01-10T13:00:00-05:00"
    [interval] = _intervals(db)
    assert interval["mode"] == "bottle"
    assert interval["amount"] == 4.5 and interval["units"] == "oz"
    assert interval["bottleType"] == "Breast Milk" and interval["notes"] == "pm"
    assert interval["start"] == START_TS


@pytest.mark.parametrize("kwargs,match", [
    ({"amount": 0}, "positive"),
    ({"amount": 3, "bottle_type": "Mixed"}, "Invalid bottle_type"),
    ({"amount": 3, "units": "cups"}, "Invalid units"),
])
async def test_log_bottle_validation(api, db, kwargs, match):
    with pytest.raises(ValueError, match=match):
        await feeding.log_bottle_feeding(CHILD, **kwargs)
    assert _intervals(db) == []


# --- log_breastfeeding --------------------------------------------------------

async def test_log_breastfeeding_with_durations_stores_seconds(api, db):
    result = await feeding.log_breastfeeding(CHILD, START, left_duration_minutes=10, right_duration_minutes=5)
    assert result["total_duration_minutes"] == 15
    assert result["last_side"] == "left"
    [interval] = _intervals(db)
    assert interval["mode"] == "breast"
    assert interval["leftDuration"] == 600 and interval["rightDuration"] == 300
    assert interval["lastSide"] == "left"
    assert db.get(f"feed/{CHILD}")["prefs"]["lastNursing"]["duration"] == 900


async def test_log_breastfeeding_single_side(api, db):
    result = await feeding.log_breastfeeding(CHILD, START, right_duration_minutes=12)
    assert result["last_side"] == "right"
    [interval] = _intervals(db)
    assert interval["leftDuration"] == 0 and interval["rightDuration"] == 720


async def test_log_breastfeeding_with_end_time(api, db):
    result = await feeding.log_breastfeeding(CHILD, START, end_time="2026-01-10T13:20:00", last_side="right")
    assert result["right_duration_minutes"] == 20 and result["left_duration_minutes"] == 0
    [interval] = _intervals(db)
    assert interval["rightDuration"] == 1200


@pytest.mark.parametrize("kwargs,match", [
    ({}, "Must provide either end_time"),
    ({"end_time": "2026-01-10T13:20:00"}, "last_side is required"),
    ({"end_time": "2026-01-10T13:20:00", "last_side": "left", "left_duration_minutes": 3}, "do not specify"),
    ({"end_time": "2026-01-10T12:00:00", "last_side": "left"}, "after start_time"),
    ({"left_duration_minutes": 5, "last_side": "middle"}, "Invalid last_side"),
    ({"left_duration_minutes": 0, "right_duration_minutes": 0}, "positive"),
])
async def test_log_breastfeeding_validation(api, db, kwargs, match):
    with pytest.raises(ValueError, match=match):
        await feeding.log_breastfeeding(CHILD, START, **kwargs)
    assert _intervals(db) == []


# --- nursing timer ------------------------------------------------------------

async def test_nursing_timer_lifecycle(api, db):
    result = await feeding.start_breastfeeding(CHILD, "Left")
    assert result["side"] == "left"
    assert _timer(db)["active"] is True and _timer(db)["activeSide"] == "left"

    switched = await feeding.switch_feeding_side(CHILD)
    assert switched["side"] == "right"
    assert "paused" not in switched["message"]
    # Switching a running session keeps it running, now on the new side
    assert _timer(db)["activeSide"] == "right"
    assert _timer(db)["paused"] is False and _timer(db)["active"] is True

    await feeding.pause_feeding(CHILD)
    assert _timer(db)["paused"] is True

    await feeding.resume_feeding(CHILD, side="left")
    assert _timer(db)["paused"] is False and _timer(db)["activeSide"] == "left"

    await feeding.complete_feeding(CHILD)
    assert _timer(db)["active"] is False
    [interval] = _intervals(db)
    assert interval["mode"] == "breast"


async def test_start_breastfeeding_invalid_side(api):
    with pytest.raises(ValueError, match="Invalid side"):
        await feeding.start_breastfeeding(CHILD, "middle")


async def test_start_breastfeeding_when_active_fails(api):
    await feeding.start_breastfeeding(CHILD, "left")
    with pytest.raises(Exception, match="already running"):
        await feeding.start_breastfeeding(CHILD, "right")


@pytest.mark.parametrize("func", [
    feeding.pause_feeding, feeding.resume_feeding, feeding.switch_feeding_side,
    feeding.complete_feeding, feeding.cancel_feeding,
])
async def test_transitions_without_session_fail(api, db, func):
    with pytest.raises(Exception, match="no active feeding session"):
        await func(CHILD)
    assert _intervals(db) == []


async def test_cancel_feeding_discards(api, db):
    await feeding.start_breastfeeding(CHILD, "left")
    await feeding.cancel_feeding(CHILD)
    assert _timer(db)["active"] is False
    assert _intervals(db) == []


# --- history ------------------------------------------------------------------

async def test_feeding_history_includes_all_modes(api, db):
    await feeding.log_breastfeeding(CHILD, START, left_duration_minutes=10, right_duration_minutes=5)
    await feeding.log_bottle_feeding(CHILD, 120, "Formula", "ml", timestamp="2026-01-10T16:00:00")

    history = await feeding.get_feeding_history(CHILD, start_date="2026-01-10", end_date="2026-01-10")
    assert [h["mode"] for h in history] == ["breast", "bottle"]
    assert history[0]["left_duration_minutes"] == 10
    assert history[0]["right_duration_minutes"] == 5
    assert history[1]["amount"] == 120 and history[1]["units"] == "ml"
    assert history[1]["bottle_type"] == "Formula"


# --- solids -------------------------------------------------------------------

def _curated(food_id, name, aka=None):
    return FirebaseCuratedFoodDocument(id=food_id, name=name, source="curated", aka=aka)


async def test_log_solids_matches_curated_and_aliases(api, db):
    api.list_solids_curated_foods = AsyncMock(return_value=[
        _curated("c1", "Banana"), _curated("c2", "Oatmeal", aka=["Oats"]),
    ])
    result = await feeding.log_solids(CHILD, ["banana", "OATS"], reaction="loved", timestamp=START)
    assert [f["name"] for f in result["foods"]] == ["Banana", "Oatmeal"]
    [interval] = _intervals(db)
    assert interval["mode"] == "solids"
    assert set(interval["foods"]) == {"c1", "c2"}
    assert interval["reactions"] == {"LOVED": True}

    history = await feeding.get_feeding_history(CHILD, start_date="2026-01-10", end_date="2026-01-10")
    assert history[0]["foods"] == ["Banana", "Oatmeal"]
    assert history[0]["reactions"] == ["LOVED"]


async def test_log_solids_unknown_food_errors_without_writing(api, db):
    with pytest.raises(ValueError, match="Unknown food"):
        await feeding.log_solids(CHILD, ["Dragonfruit"])
    assert _intervals(db) == []
    assert db.subcollection(f"types/{CHILD}/custom") == []


async def test_log_solids_creates_missing_custom_food(api, db):
    result = await feeding.log_solids(CHILD, ["Dragonfruit"], create_missing_foods=True)
    assert result["created_foods"] == ["Dragonfruit"]
    [custom] = db.subcollection(f"types/{CHILD}/custom")
    assert custom["name"] == "Dragonfruit"

    # Second time it is found as an existing custom food
    again = await feeding.log_solids(CHILD, ["dragonfruit"])
    assert again["created_foods"] == []
    assert again["foods"] == [{"name": "Dragonfruit", "source": "custom"}]


async def test_log_solids_invalid_reaction(api):
    with pytest.raises(ValueError, match="Invalid reaction"):
        await feeding.log_solids(CHILD, ["Banana"], reaction="yum")


async def test_search_solid_foods(api):
    api.list_solids_curated_foods = AsyncMock(return_value=[
        _curated("c1", "Banana"), _curated("c2", "Oatmeal", aka=["Oats"]), _curated("c3", "Peas"),
    ])
    names = [r["name"] for r in await feeding.search_solid_foods(CHILD, "oat")]
    assert names == ["Oatmeal"]
