"""Tests for pump, activity and active-timer tools (real huckleberry-api, in-memory Firestore)."""

import pytest

from huckleberry_mcp.tools import activity, feeding, pump, sleep, timers
from tests.conftest import CHILD

START = "2026-01-10T13:00:00"
START_TS = 1768068000


def _pump_rows(db):
    return sorted(db.subcollection(f"pump/{CHILD}/intervals"), key=lambda i: i["start"])


def _activity_rows(db):
    return sorted(db.subcollection(f"activities/{CHILD}/intervals"), key=lambda i: i["start"])


# --- pump ---------------------------------------------------------------------

async def test_log_pump_total(api, db):
    result = await pump.log_pump(CHILD, start_time=START, duration_minutes=15, total_amount=4, units="oz")
    assert result["total_amount"] == 4
    [row] = _pump_rows(db)
    assert row["entryMode"] == "total"
    assert row["leftAmount"] == 2 and row["rightAmount"] == 2
    assert row["duration"] == 900 and row["start"] == START_TS


async def test_log_pump_one_side_fills_other_with_zero(api, db):
    await pump.log_pump(CHILD, start_time=START, left_amount=3)
    [row] = _pump_rows(db)
    assert row["entryMode"] == "leftright"
    assert row["leftAmount"] == 3 and row["rightAmount"] == 0


@pytest.mark.parametrize("kwargs,match", [
    ({}, "Provide total_amount"),
    ({"total_amount": 4, "left_amount": 1}, "not both"),
    ({"left_amount": -1}, "must not be negative"),
    ({"total_amount": 4, "units": "cups"}, "Invalid units"),
])
async def test_log_pump_validation(api, db, kwargs, match):
    with pytest.raises(ValueError, match=match):
        await pump.log_pump(CHILD, **kwargs)
    assert _pump_rows(db) == []


async def test_pump_timer_lifecycle(api, db):
    await pump.start_pump(CHILD)
    await pump.pause_pump(CHILD)
    await pump.resume_pump(CHILD)
    result = await pump.complete_pump(CHILD, left_amount=2, right_amount=1.5, units="oz")
    assert result["total_amount"] == 3.5
    assert db.get(f"pump/{CHILD}")["timer"]["active"] is False
    [row] = _pump_rows(db)
    assert row["leftAmount"] == 2 and row["rightAmount"] == 1.5 and row["units"] == "oz"

    history = await pump.get_pump_history(CHILD)
    assert history[0]["total_amount"] == 3.5


async def test_pump_transitions_without_session_fail(api, db):
    for func in (pump.pause_pump, pump.resume_pump, pump.cancel_pump):
        with pytest.raises(Exception, match="no active pumping session"):
            await func(CHILD)
    with pytest.raises(Exception, match="no active pumping session"):
        await pump.complete_pump(CHILD, total_amount=2)
    assert _pump_rows(db) == []


async def test_pump_double_start_fails(api):
    await pump.start_pump(CHILD)
    with pytest.raises(Exception, match="already running"):
        await pump.start_pump(CHILD)


async def test_pump_cancel(api, db):
    await pump.start_pump(CHILD)
    await pump.cancel_pump(CHILD)
    assert db.get(f"pump/{CHILD}")["timer"]["active"] is False
    assert _pump_rows(db) == []


# --- activity -----------------------------------------------------------------

@pytest.mark.parametrize("raw,expected", [
    ("tummyTime", "tummyTime"), ("tummy time", "tummyTime"), ("TUMMY_TIME", "tummyTime"),
    ("bath", "bath"), ("brush-teeth", "brushTeeth"),
])
def test_normalize_activity(raw, expected):
    assert activity.normalize_activity(raw) == expected


def test_normalize_activity_invalid():
    with pytest.raises(ValueError, match="Invalid activity"):
        activity.normalize_activity("swimming")


async def test_log_activity_with_duration(api, db):
    result = await activity.log_activity(CHILD, "tummy time", start_time=START, duration_minutes=10)
    assert result["activity"] == "tummyTime" and result["duration_minutes"] == 10
    [row] = _activity_rows(db)
    assert row["mode"] == "tummyTime" and row["duration"] == 600 and row["start"] == START_TS


async def test_log_activity_with_end_time(api, db):
    await activity.log_activity(CHILD, "bath", start_time=START, end_time="2026-01-10T13:20:00")
    [row] = _activity_rows(db)
    assert row["duration"] == 1200


async def test_log_activity_conflicting_args(api):
    with pytest.raises(ValueError, match="not both"):
        await activity.log_activity(CHILD, "bath", start_time=START, end_time=START, duration_minutes=3)


async def test_activity_timer_lifecycle_and_switch(api, db):
    await activity.start_activity(CHILD, "bath")
    with pytest.raises(Exception, match="bath is already being timed"):
        await activity.start_activity(CHILD, "tummyTime")

    switched = await activity.switch_activity(CHILD, "storyTime")
    assert switched["previous_activity"] == "bath" and switched["activity"] == "storyTime"

    paused = await activity.pause_activity(CHILD)
    assert paused["activity"] == "storyTime"
    await activity.resume_activity(CHILD)
    done = await activity.complete_activity(CHILD, notes="read 3 books")
    assert done["activity"] == "storyTime"

    [row] = _activity_rows(db)
    assert row["mode"] == "storyTime" and row["notes"] == "read 3 books"

    history = await activity.get_activity_history(CHILD, activity="story time")
    assert len(history) == 1 and history[0]["activity"] == "storyTime"


async def test_activity_transitions_without_timer_fail(api, db):
    for func in (activity.pause_activity, activity.resume_activity,
                 activity.complete_activity, activity.cancel_activity):
        with pytest.raises(Exception, match="no active activity timer"):
            await func(CHILD)
    with pytest.raises(Exception, match="no active"):
        await activity.pause_activity(CHILD, "bath")
    with pytest.raises(Exception, match="no active activity timer"):
        await activity.switch_activity(CHILD, "bath")
    assert _activity_rows(db) == []


async def test_activity_cancel(api, db):
    await activity.start_activity(CHILD, "outdoor play")
    await activity.cancel_activity(CHILD, "outdoorPlay")
    assert _activity_rows(db) == []
    assert (await timers.get_active_timers(CHILD))["activity"]["state"] == "idle"


# --- get_active_timers --------------------------------------------------------

async def test_get_active_timers_idle(api):
    status = await timers.get_active_timers(CHILD)
    assert {k: v["state"] for k, v in status.items()} == {
        "sleep": "idle", "feeding": "idle", "pump": "idle", "activity": "idle",
    }


async def test_get_active_timers_reports_running_and_paused(api):
    await sleep.start_sleep(CHILD, start_time=START)
    await feeding.start_breastfeeding(CHILD, "right")
    await pump.start_pump(CHILD)
    await pump.pause_pump(CHILD)
    await activity.start_activity(CHILD, "bath")

    status = await timers.get_active_timers(CHILD)
    assert status["sleep"] == {"state": "running", "start_time": "2026-01-10T13:00:00-05:00"}
    assert status["feeding"]["state"] == "running" and status["feeding"]["active_side"] == "right"
    assert status["pump"]["state"] == "paused"
    assert status["activity"]["state"] == "running" and status["activity"]["activity"] == "bath"


# --- review fixes -------------------------------------------------------------

async def test_writes_work_for_child_without_tracker_docs(api, db):
    """A child who never used pump/activities/health in the app has no root docs."""
    assert db.get(f"pump/{CHILD}") is None
    await pump.log_pump(CHILD, start_time=START, total_amount=2)
    await activity.log_activity(CHILD, "bath", start_time=START, duration_minutes=5)
    assert len(_pump_rows(db)) == 1 and len(_activity_rows(db)) == 1
    assert db.get(f"pump/{CHILD}")["prefs"]["lastPump"]


async def test_log_activity_refuses_while_same_activity_timer_running(api, db):
    await activity.start_activity(CHILD, "tummyTime")
    with pytest.raises(Exception, match="timer is in progress"):
        await activity.log_activity(CHILD, "tummy time", start_time=START, duration_minutes=5)
    assert (await timers.get_active_timers(CHILD))["activity"]["state"] == "running"
    assert _activity_rows(db) == []
    # A different activity can still be logged
    await activity.log_activity(CHILD, "bath", start_time=START, duration_minutes=5)


async def test_complete_pump_defaults_to_timer_units(api, db):
    await pump.start_pump(CHILD)
    await pump.complete_pump(CHILD, total_amount=100)
    assert _pump_rows(db)[0]["units"] == "ml"
    history = await pump.get_pump_history(CHILD)
    assert history[0]["left_amount"] is None and history[0]["total_amount"] == 100


async def test_switch_side_while_paused_stays_paused(api, db):
    await feeding.start_breastfeeding(CHILD, "left")
    await feeding.pause_feeding(CHILD)
    result = await feeding.switch_feeding_side(CHILD)
    assert result["side"] == "right" and "still paused" in result["message"]
    status = await timers.get_active_timers(CHILD)
    assert status["feeding"]["state"] == "paused"
    assert status["feeding"]["active_side"] == "right"


async def test_complete_feeding_without_start_time_errors(api, db):
    await feeding.start_breastfeeding(CHILD, "left")
    feed = db.docs[f"feed/{CHILD}"]
    feed["timer"]["timerStartTime"] = None
    with pytest.raises(Exception, match="no recorded start time"):
        await feeding.complete_feeding(CHILD)


async def test_active_feeding_timer_exact_values(api, db):
    """start_time is seconds-based for feeding; side durations are reported in minutes."""
    await feeding.start_breastfeeding(CHILD, "left", start_time=START)
    timer = db.docs[f"feed/{CHILD}"]["timer"]
    timer["leftDuration"] = 600.0  # 10 minutes already accumulated on the left
    timer["rightDuration"] = 90.0
    status = (await timers.get_active_timers(CHILD))["feeding"]
    assert status["start_time"] == "2026-01-10T13:00:00-05:00"
    assert status["left_duration_minutes"] == 10
    assert status["right_duration_minutes"] == 1


async def test_active_pump_and_activity_exact_start(api):
    await pump.start_pump(CHILD, start_time=START)
    await activity.start_activity(CHILD, "bath", start_time=START)
    status = await timers.get_active_timers(CHILD)
    assert status["pump"]["start_time"] == "2026-01-10T13:00:00-05:00"
    assert status["activity"]["start_time"] == "2026-01-10T13:00:00-05:00"
