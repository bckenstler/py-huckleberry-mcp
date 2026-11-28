"""History edge cases: multi-entry batch documents and DST days."""

from huckleberry_mcp.tools import feeding, sleep
from huckleberry_mcp.utils import parse_iso_datetime
from tests.conftest import CHILD, TZ

JAN10_13H = 1768068000  # 2026-01-10T13:00:00-05:00


async def test_sleep_history_includes_multi_entry_batches(api, db):
    db.seed(f"sleep/{CHILD}/intervals/batch1", {
        "multi": True,
        "data": {
            "a": {"start": JAN10_13H + 3600, "duration": 1800, "offset": 300},
            "b": {"start": JAN10_13H - 30 * 86400, "duration": 1800, "offset": 300},  # out of range
        },
    })
    await sleep.log_sleep(CHILD, start_time="2026-01-10T13:00:00", duration_minutes=20)
    history = await sleep.get_sleep_history(CHILD, start_date="2026-01-10", end_date="2026-01-10")
    assert [h["start_time"] for h in history] == [
        "2026-01-10T13:00:00-05:00", "2026-01-10T14:00:00-05:00",
    ]


async def test_feeding_history_multi_batch_with_mixed_modes(api, db):
    db.seed(f"feed/{CHILD}/intervals/batch1", {
        "multi": True,
        "data": {
            "a": {"mode": "bottle", "start": JAN10_13H, "bottleType": "Formula",
                  "amount": 90, "units": "ml", "offset": 300},
            "b": {"mode": "breast", "start": JAN10_13H + 600, "lastSide": "right",
                  "leftDuration": 300, "rightDuration": 420, "offset": 300},
        },
    })
    history = await feeding.get_feeding_history(CHILD, start_date="2026-01-10", end_date="2026-01-10")
    assert [h["mode"] for h in history] == ["bottle", "breast"]
    assert history[0]["left_duration_minutes"] is None
    assert history[1]["left_duration_minutes"] == 5 and history[1]["right_duration_minutes"] == 7


async def test_history_on_spring_forward_day(api):
    # 2026-03-08 is a 23-hour day in New York
    await sleep.log_sleep(CHILD, start_time="2026-03-08T23:30:00", duration_minutes=10)
    await sleep.log_sleep(CHILD, start_time="2026-03-09T00:10:00", duration_minutes=10)
    history = await sleep.get_sleep_history(CHILD, start_date="2026-03-08", end_date="2026-03-08")
    assert [h["start_time"] for h in history] == ["2026-03-08T23:30:00-04:00"]


def test_ambiguous_fall_back_time_uses_first_occurrence():
    # 01:30 happens twice on 2026-11-01 in New York; Python's default (fold=0) is the EDT one
    assert parse_iso_datetime("2026-11-01T01:30:00", TZ).utcoffset().total_seconds() == -4 * 3600
