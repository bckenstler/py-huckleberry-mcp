"""Tests for sleep tools, exercising the real huckleberry-api against the in-memory Firestore."""

import time

import pytest

from huckleberry_mcp.tools import sleep
from tests.conftest import CHILD


def _timer(db):
    return (db.get(f"sleep/{CHILD}") or {}).get("timer")


def _intervals(db):
    return db.subcollection(f"sleep/{CHILD}/intervals")


async def test_full_timer_lifecycle(api, db):
    result = await sleep.start_sleep(CHILD)
    assert result["success"] is True and "started" in result["message"]
    assert _timer(db)["active"] is True and _timer(db)["paused"] is False

    await sleep.pause_sleep(CHILD)
    assert _timer(db)["paused"] is True

    await sleep.resume_sleep(CHILD)
    assert _timer(db)["paused"] is False

    await sleep.complete_sleep(CHILD)
    assert _timer(db)["active"] is False
    assert len(_intervals(db)) == 1


async def test_start_with_start_time_records_it(api, db):
    await sleep.start_sleep(CHILD, start_time="2026-01-10T13:00:00")
    # 13:00 EST == 18:00 UTC
    assert _timer(db)["timerStartTime"] == pytest.approx(1768068000 * 1000)


async def test_start_when_active_without_start_time_fails(api, db):
    await sleep.start_sleep(CHILD)
    with pytest.raises(Exception, match="already running"):
        await sleep.start_sleep(CHILD)


async def test_start_when_active_with_start_time_adjusts(api, db):
    await sleep.start_sleep(CHILD)
    result = await sleep.start_sleep(CHILD, start_time="2026-01-10T13:00:00")
    assert "adjusted" in result["message"]
    assert _timer(db)["timerStartTime"] == pytest.approx(1768068000 * 1000)


@pytest.mark.parametrize("func,match", [
    (sleep.pause_sleep, "no active sleep session"),
    (sleep.resume_sleep, "no active sleep session"),
    (sleep.complete_sleep, "no active sleep session"),
    (sleep.cancel_sleep, "no active sleep session"),
])
async def test_transitions_without_session_fail(api, db, func, match):
    with pytest.raises(Exception, match=match):
        await func(CHILD)
    assert _intervals(db) == []


async def test_resume_when_running_fails(api, db):
    await sleep.start_sleep(CHILD)
    with pytest.raises(Exception, match="running, not paused"):
        await sleep.resume_sleep(CHILD)


async def test_pause_when_paused_fails(api, db):
    await sleep.start_sleep(CHILD)
    await sleep.pause_sleep(CHILD)
    with pytest.raises(Exception, match="is paused"):
        await sleep.pause_sleep(CHILD)


async def test_cancel_discards(api, db):
    await sleep.start_sleep(CHILD)
    await sleep.cancel_sleep(CHILD)
    assert _timer(db)["active"] is False
    assert _intervals(db) == []


async def test_complete_with_explicit_times(api, db):
    await sleep.start_sleep(CHILD)
    await sleep.complete_sleep(CHILD, start_time="2026-01-10T13:00:00", end_time="2026-01-10T14:30:00")
    [interval] = _intervals(db)
    assert interval["start"] == 1768068000
    assert interval["duration"] == 90 * 60


async def test_log_sleep_with_duration(api, db):
    result = await sleep.log_sleep(CHILD, start_time="2026-01-10T13:00:00", duration_minutes=45, notes="crib")
    assert result["duration_minutes"] == 45
    assert result["start_time"] == "2026-01-10T13:00:00-05:00"
    assert result["end_time"] == "2026-01-10T13:45:00-05:00"
    [interval] = _intervals(db)
    assert interval["start"] == 1768068000 and interval["duration"] == 45 * 60
    assert interval["details"]["notes"] == "crib"
    assert db.get(f"sleep/{CHILD}")["prefs"]["lastSleep"]["duration"] == 45 * 60


async def test_log_sleep_with_end_time(api, db):
    result = await sleep.log_sleep(CHILD, start_time="2026-01-10T13:00:00", end_time="2026-01-10T15:00:00")
    assert result["duration_minutes"] == 120


@pytest.mark.parametrize("kwargs,match", [
    ({}, "Either end_time or duration_minutes"),
    ({"end_time": "2026-01-10T15:00:00", "duration_minutes": 5}, "not both"),
    ({"end_time": "2026-01-10T12:00:00"}, "after start_time"),
    ({"duration_minutes": 0}, "positive"),
])
async def test_log_sleep_validation(api, db, kwargs, match):
    with pytest.raises(ValueError, match=match):
        await sleep.log_sleep(CHILD, start_time="2026-01-10T13:00:00", **kwargs)
    assert _intervals(db) == []


async def test_invalid_child(api):
    with pytest.raises(ValueError, match="Invalid child_uid"):
        await sleep.start_sleep("nope")


async def test_history_round_trip_and_inclusive_end_date(api, db):
    await sleep.log_sleep(CHILD, start_time="2026-01-11T20:00:00", duration_minutes=600)
    await sleep.log_sleep(CHILD, start_time="2026-01-10T13:00:00", duration_minutes=60)
    await sleep.log_sleep(CHILD, start_time="2026-01-12T13:00:00", duration_minutes=60)

    history = await sleep.get_sleep_history(CHILD, start_date="2026-01-10", end_date="2026-01-11")
    assert [h["start_time"] for h in history] == [
        "2026-01-10T13:00:00-05:00",
        "2026-01-11T20:00:00-05:00",
    ]
    assert history[1]["end_time"] == "2026-01-12T06:00:00-05:00"
    assert history[1]["duration_minutes"] == 600


async def test_history_default_range(api, db):
    await sleep.log_sleep(CHILD, start_time=_iso_hours_ago(3), duration_minutes=30)
    assert len(await sleep.get_sleep_history(CHILD)) == 1


async def test_history_bad_date(api):
    with pytest.raises(ValueError, match="start_date"):
        await sleep.get_sleep_history(CHILD, start_date="Jan 5")


def _iso_hours_ago(hours: float) -> str:
    from datetime import datetime, timezone
    return datetime.fromtimestamp(time.time() - hours * 3600, tz=timezone.utc).isoformat()
