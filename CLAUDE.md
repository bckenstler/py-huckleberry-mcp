# CLAUDE.md

MCP server (FastMCP) exposing the Huckleberry baby-tracking app as tools, built on the
unofficial async [`huckleberry-api`](https://github.com/Woyken/py-huckleberry-api) client
(pinned `>=0.5.2,<0.6`). Tools live in `src/huckleberry_mcp/tools/`, one module per tracker,
each with a `register_*_tools(mcp)` called from `server.py`.

## Commands

Python **3.14** is required (huckleberry-api needs 3.14+) and pinned in `.python-version`:
some dependencies (e.g. `rpds-py`) have no Python 3.15 builds yet, so don't remove the pin
until they do. `uv` installs 3.14 automatically.

```bash
uv sync --extra dev
uv run ruff check src tests     # lint
uv run mypy                     # type check (config in pyproject.toml)
uv run pytest -q                # all tests
UPDATE_SNAPSHOTS=1 uv run pytest tests/test_schema_snapshot.py   # after an intended tool interface change
```

CI (`.github/workflows/ci.yml`) runs ruff, mypy, pytest and a stdio smoke test on Linux and
macOS, a plain `pip install`, and a weekly run against the newest huckleberry-api release.

## Writing tools

- Decorate every tool with `@tool_errors("<action>")` from `tools/errors.py` instead of
  try/except. `ValueError` (bad input) passes through unchanged; anything else becomes
  `Failed to <action>: <cause>`. Use `health=True` for tools that write health data.
- Call `await validate_child_uid(child_uid)` first, then `api = await get_authenticated_api()`.
- Every huckleberry-api method is `async` - always `await` it.
- Take times as ISO strings and parse with `parse_iso_datetime` / `resolve_time` (naive times
  are in `HUCKLEBERRY_TIMEZONE`, via `get_user_timezone()`); history dates go through
  `resolve_date_range`, where `end_date` is inclusive.
- Validate enum-like strings with `require_choice` / `optional_choice` against tuples typed
  with the library's `Literal` types, and pass the *returned* value to the library (mypy
  relies on the narrowing; returning the raw input has caused bugs).
- Inputs and outputs are in minutes and local ISO times; the library stores seconds
  (timers: sleep/pump/activity in ms, feeding in s).
- Docstrings are the MCP tool descriptions the model sees - keep Args/Returns accurate.

## Library behaviour to work around

These are real huckleberry-api 0.5 behaviours; each has a test, don't remove the workaround:

- **Invalid timer actions silently do nothing** (e.g. pausing when nothing runs). Timer tools
  read state first via `tools/timers.py` (`require_state`) and raise a clear error.
- **First-ever writes to a tracker can half-fail**: some library writes save the history row,
  then `update()` a root doc that may not exist. Call `ensure_tracker_document` before
  pump/activity/health logging.
- `switch_nursing_side` always resumes a paused session - the tool re-pauses it.
- `log_activity` resets that activity's live timer - the tool refuses while it runs.
- `complete_nursing` silently saves nothing if the timer lacks a start time - the tool errors.
- **History silently truncates**: the library's `list_*` methods stop at the first entry that
  fails validation and return the partial list (they only log "Error fetching ..."). History
  tools call `read_history` (`tools/history.py`), which detects that log, re-reads entry by
  entry, and appends a `{"warning", "skipped"}` item. Always use it for history reads.
  It depends on library internals (log name/text, `_get_firestore_client`, storage layout);
  `tests/test_library_contract.py` pins each one. **Before bumping huckleberry-api**, run
  `uv pip install --upgrade-package huckleberry-api huckleberry-api && uv run pytest tests/test_library_contract.py`:
  a failure names the broken assumption, and a "Good news" failure means upstream #84 is fixed
  and the guard can be simplified.
  Filtered history tools must pass `skipped` through `skipped_for_mode` so they only warn
  about entries of the kind asked for. If the host silences the library's logger (level,
  `disabled`, filters, `logging.disable`), detection is impossible, so `read_history` always
  does the entry-by-entry read instead. A persistent `GoogleAPICallError` intentionally
  surfaces as a tool error instead of an empty history.
  Detection is per call (a contextvar), so concurrent reads don't trigger each other. One
  permanent `_LibraryLogDispatcher` on the library logger routes records to the calling read
  and, when the host has no handler of its own, prints every library WARNING+ record to stderr
  once (any attached handler would otherwise suppress Python's last-resort output). Once any batched
  document holds an unreadable entry, every read of that tracker takes the re-read path.
- Pump and activity timers have no public getter; `timers.py` reads them through
  `api._get_firestore_client()` plus the library's public pydantic models.

## Growth units (verified against app-entered data)

The app stores imperial weight as **decimal pounds** under `lbs.oz` (6 lb 3 oz = 6.1875),
imperial height as **decimal feet** under `ft.in` (18.5 in = 1.5417), and head circumference
in inches under `hin`. The library passes values through unchanged, so `log_growth` converts
inches -> feet and `growth_reading` converts back. Earlier versions of this server wrote
`lbs`/`in` (pounds/inches); the app reads those, but the library rejects them and then fails
every health write for that child - `repair_growth_units` (`tools/legacy.py`) converts them.

## Tests

- Tests run the **real** huckleberry-api against `tests/fake_firestore.py`, an in-memory
  Firestore whose writes go through google-cloud-firestore's own write builders. Don't mock
  library methods; seed documents with `db.seed(...)` and assert on stored data.
- Fixtures in `tests/conftest.py`: `db` (fake store with a user and two children) and `api`
  (authenticated client wired to it). Tracker root docs are deliberately not seeded. An
  autouse fixture blocks real logins.
- `test_timer_state_machine.py` (Hypothesis) checks random timer action sequences against a
  model - extend it when adding timer behaviour. `test_properties.py` covers time/units.
- `test_schema_snapshot.py` fails on any tool interface change; regenerate deliberately.
- Firestore maps are unordered: sort anything built from map values before returning it.

## Safety

- Never write to a real Huckleberry account (tests, scripts, or a connected Huckleberry MCP)
  without explicit permission; read-only checks also need the user's OK. Credentials come
  only from `HUCKLEBERRY_EMAIL` / `HUCKLEBERRY_PASSWORD` / `HUCKLEBERRY_TIMEZONE`.
- `repair_growth_units` edits stored data: always dry-run first.
