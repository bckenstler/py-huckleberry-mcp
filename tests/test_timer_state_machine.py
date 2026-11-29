"""Model-based tests for the timer tools (sleep, breastfeeding, pumping, activities).

Hypothesis drives random sequences of timer actions through the real tools and
the real huckleberry-api (over the in-memory Firestore), and checks after every
step that:
- an action fails exactly when the model says it is invalid in the current state
- get_active_timers reports the state the model expects
- completing saves exactly one history entry, cancelling saves none
- saved durations are never negative
- a paused feeding stays paused across a side switch, and a running one keeps running

Failures shrink to a minimal reproducing sequence of tool calls.
"""

import asyncio
import time
from unittest.mock import AsyncMock, MagicMock

from huckleberry_api import HuckleberryAPI
from hypothesis import HealthCheck, settings
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, invariant, precondition, rule

from huckleberry_mcp import auth
from huckleberry_mcp.tools import activity, feeding, pump, sleep, timers
from huckleberry_mcp.tools.timers import ACTIVITY_MODES
from tests.conftest import CHILD, TZ_NAME, USER_UID
from tests.fake_firestore import FakeFirestore

# Valid transitions: action -> states it is allowed from, and the resulting state
TRANSITIONS = {
    "start": ({"idle"}, "running"),
    "pause": ({"running"}, "paused"),
    "resume": ({"paused"}, "running"),
    "complete": ({"running", "paused"}, "idle"),
    "cancel": ({"running", "paused"}, "idle"),
}

SIMPLE_TRACKERS = {
    # tracker -> (tool functions per action, history collection)
    "sleep": (
        {
            "start": sleep.start_sleep,
            "pause": sleep.pause_sleep,
            "resume": sleep.resume_sleep,
            "complete": sleep.complete_sleep,
            "cancel": sleep.cancel_sleep,
        },
        f"sleep/{CHILD}/intervals",
    ),
    "pump": (
        {
            "start": pump.start_pump,
            "pause": pump.pause_pump,
            "resume": pump.resume_pump,
            "complete": lambda c: pump.complete_pump(c, total_amount=1.0),
            "cancel": pump.cancel_pump,
        },
        f"pump/{CHILD}/intervals",
    ),
}


def _make_api(db: FakeFirestore) -> HuckleberryAPI:
    instance = HuckleberryAPI(
        email="parent@example.com", password="secret", timezone=TZ_NAME, websession=MagicMock()
    )
    instance.id_token = "token"
    instance.refresh_token = "refresh"
    instance.user_uid = USER_UID
    instance.token_expires_at = time.time() + 3600
    instance._get_firestore_client = AsyncMock(return_value=db)
    instance.ensure_session = AsyncMock()
    return instance


class TimerMachine(RuleBasedStateMachine):
    def __init__(self):
        super().__init__()
        self.loop = asyncio.new_event_loop()
        self.db = FakeFirestore()
        self.db.seed(f"users/{USER_UID}", {"childList": [{"cid": CHILD, "nickname": "Ally"}]})
        self.db.seed(f"childs/{CHILD}", {"childsName": "Alice"})

        self._saved_auth = auth._auth
        fresh = auth.HuckleberryAuth()
        fresh.api = _make_api(self.db)
        fresh.timezone = TZ_NAME
        auth._auth = fresh

        self.state = {"sleep": "idle", "pump": "idle", "feeding": "idle", "activity": "idle"}
        self.saved = {"sleep": 0, "pump": 0, "feeding": 0, "activity": 0}
        self.feeding_side: str | None = None
        self.activity_mode: str | None = None

    def teardown(self):
        auth._auth = self._saved_auth
        self.loop.close()

    def run(self, coro_fn, *args, should_fail: bool):
        """Run one tool call; assert it fails exactly when the model says it should."""
        try:
            result = self.loop.run_until_complete(coro_fn(*args))
        except Exception as e:
            assert should_fail, f"{coro_fn.__name__}{args} failed unexpectedly: {e}"
            return None
        assert not should_fail, f"{coro_fn.__name__}{args} succeeded but should have been rejected"
        return result

    # --- sleep and pump: identical state machines ------------------------------

    @rule(tracker=st.sampled_from(sorted(SIMPLE_TRACKERS)), action=st.sampled_from(sorted(TRANSITIONS)))
    def simple_timer_action(self, tracker, action):
        funcs, _ = SIMPLE_TRACKERS[tracker]
        allowed_from, next_state = TRANSITIONS[action]
        valid = self.state[tracker] in allowed_from
        self.run(funcs[action], CHILD, should_fail=not valid)
        if valid:
            self.state[tracker] = next_state
            if action == "complete":
                self.saved[tracker] += 1

    # --- breastfeeding: adds side handling and switching -----------------------

    @rule(side=st.sampled_from(["left", "right"]))
    def feeding_start(self, side):
        valid = self.state["feeding"] == "idle"
        self.run(feeding.start_breastfeeding, CHILD, side, should_fail=not valid)
        if valid:
            self.state["feeding"], self.feeding_side = "running", side

    @rule(action=st.sampled_from(["pause", "resume", "complete", "cancel"]))
    def feeding_action(self, action):
        funcs = {
            "pause": feeding.pause_feeding,
            "resume": feeding.resume_feeding,
            "complete": feeding.complete_feeding,
            "cancel": feeding.cancel_feeding,
        }
        allowed_from, next_state = TRANSITIONS[action]
        valid = self.state["feeding"] in allowed_from
        self.run(funcs[action], CHILD, should_fail=not valid)
        if valid:
            self.state["feeding"] = next_state
            if next_state == "idle":
                self.feeding_side = None
            if action == "complete":
                self.saved["feeding"] += 1

    @rule()
    def feeding_switch(self):
        valid = self.state["feeding"] in {"running", "paused"}
        result = self.run(feeding.switch_feeding_side, CHILD, should_fail=not valid)
        if valid:
            expected = "right" if self.feeding_side == "left" else "left"
            assert result["side"] == expected
            self.feeding_side = expected  # state (running/paused) must not change

    # --- activities: one timer shared across modes ------------------------------

    @rule(mode=st.sampled_from(ACTIVITY_MODES))
    def activity_start(self, mode):
        valid = self.state["activity"] == "idle"
        self.run(activity.start_activity, CHILD, mode, should_fail=not valid)
        if valid:
            self.state["activity"], self.activity_mode = "running", mode

    @rule(mode=st.sampled_from(ACTIVITY_MODES))
    def activity_switch(self, mode):
        valid = self.state["activity"] != "idle" and mode != self.activity_mode
        self.run(activity.switch_activity, CHILD, mode, should_fail=not valid)
        if valid:
            self.activity_mode = mode

    @rule(action=st.sampled_from(["pause", "resume", "complete", "cancel"]))
    def activity_action(self, action):
        funcs = {
            "pause": activity.pause_activity,
            "resume": activity.resume_activity,
            "complete": activity.complete_activity,
            "cancel": activity.cancel_activity,
        }
        allowed_from, next_state = TRANSITIONS[action]
        valid = self.state["activity"] in allowed_from
        self.run(funcs[action], CHILD, should_fail=not valid)
        if valid:
            self.state["activity"] = next_state
            if next_state == "idle":
                self.activity_mode = None
            if action == "complete":
                self.saved["activity"] += 1

    @precondition(lambda self: self.state["activity"] != "idle")
    @rule()
    def log_activity_of_running_mode_is_refused(self):
        self.run(activity.log_activity, CHILD, self.activity_mode, None, 5, should_fail=True)

    # --- invariants checked after every step ------------------------------------

    @invariant()
    def reported_state_matches_model(self):
        status = self.loop.run_until_complete(timers.get_active_timers(CHILD))
        assert status["sleep"]["state"] == self.state["sleep"]
        assert status["pump"]["state"] == self.state["pump"]
        assert status["feeding"]["state"] == self.state["feeding"]
        assert status["activity"]["state"] == self.state["activity"]
        if self.state["feeding"] != "idle":
            assert status["feeding"]["active_side"] == self.feeding_side
        if self.state["activity"] != "idle":
            assert status["activity"]["activity"] == self.activity_mode

    @invariant()
    def history_matches_completions(self):
        assert len(self.db.subcollection(f"sleep/{CHILD}/intervals")) == self.saved["sleep"]
        assert len(self.db.subcollection(f"pump/{CHILD}/intervals")) == self.saved["pump"]
        assert len(self.db.subcollection(f"feed/{CHILD}/intervals")) == self.saved["feeding"]
        assert len(self.db.subcollection(f"activities/{CHILD}/intervals")) == self.saved["activity"]

    @invariant()
    def saved_durations_are_non_negative(self):
        for path, fields in (
            (f"sleep/{CHILD}/intervals", ("duration",)),
            (f"pump/{CHILD}/intervals", ("duration",)),
            (f"feed/{CHILD}/intervals", ("leftDuration", "rightDuration")),
            (f"activities/{CHILD}/intervals", ("duration",)),
        ):
            for row in self.db.subcollection(path):
                for field in fields:
                    assert (row.get(field) or 0) >= 0, (path, field, row)


TimerMachine.TestCase.settings = settings(
    max_examples=75,
    stateful_step_count=30,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow],
)


test_timer_state_machine = TimerMachine.TestCase
