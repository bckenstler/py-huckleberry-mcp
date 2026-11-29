# Huckleberry MCP Server

> **Disclaimer**: This is an unofficial, community-built project. It is not sponsored, endorsed, or supported by Huckleberry. Use at your own risk.

A Model Context Protocol (MCP) server built with FastMCP that interfaces with the Huckleberry baby tracking API, enabling Claude to help you track your baby's sleep, feeding, diaper changes, and growth measurements through natural conversation.

## Features

- **Child Management**: List and manage multiple child profiles
- **Sleep Tracking**: Start, pause, resume, complete, and cancel sleep sessions, or log past sleeps
- **Feeding Tracking**: Breastfeeding timer with side switching, bottle feeds, and solid food meals
- **Pumping**: Pump timer or direct logging, with per-side or total amounts
- **Diaper & Potty**: Diaper changes (type, amount, color, consistency, rash) and potty-training events
- **Growth & Health**: Weight, height, head circumference, temperature, and medicine doses
- **Activities**: Bath, tummy time, story time, screen time, skin-to-skin, indoor/outdoor play, brushing teeth
- **Live status**: See which timers are running or paused right now

## Prerequisites

- Python 3.14 (required by `huckleberry-api` 0.2+; `uv sync` downloads it automatically).
  The repo's `.python-version` pins 3.14 because some dependencies don't ship Python 3.15
  builds yet - with pip, create the virtualenv with `python3.14` rather than a newer Python.
- A Huckleberry account with valid credentials
- Claude Desktop application (for integration)
- `uv` package manager (recommended) or `pip`

## Installation

### Using uv (Recommended)

```bash
# Clone or navigate to the project directory
cd /path/to/huckleberry-mcp
uv sync
```

### Using pip

```bash
cd /path/to/huckleberry-mcp
python3.14 -m pip install -e .
```

## Architecture

This server uses the [FastMCP](https://github.com/jlowin/fastmcp) framework and the async
[py-huckleberry-api](https://github.com/Woyken/py-huckleberry-api) client (0.5.x). FastMCP provides:

- Automatic tool registration
- Schema generation from type hints and docstrings
- Built-in error handling and protocol compliance
- Support for multiple transport types (STDIO, HTTP)

The server implements 47 tools across 10 categories (children & status, sleep, feeding,
solids, pumping, diaper/potty, growth, health, activities, maintenance).

All tools use lazy authentication - credentials are validated on first tool use rather than at server startup.

## Authentication Setup

The server requires your Huckleberry credentials to be configured as environment variables.

### Claude Desktop Configuration (Recommended)

Add the server to your Claude Desktop configuration file with your credentials:

**macOS**: `~/Library/Application Support/Claude/claude_desktop_config.json`
**Windows**: `%APPDATA%\Claude\claude_desktop_config.json`
**Linux**: `~/.config/Claude/claude_desktop_config.json`

```json
{
  "mcpServers": {
    "huckleberry": {
      "command": "uv",
      "args": [
        "--directory",
        "/absolute/path/to/huckleberry-mcp",
        "run",
        "huckleberry-mcp"
      ],
      "env": {
        "HUCKLEBERRY_EMAIL": "your-email@example.com",
        "HUCKLEBERRY_PASSWORD": "your-password",
        "HUCKLEBERRY_TIMEZONE": "America/New_York"
      }
    }
  }
}
```

**Important**:
- Replace `/absolute/path/to/huckleberry-mcp` with the actual absolute path to this project
- On macOS, if using Anaconda, specify the full path to `uv`: `/Users/your-username/anaconda3/bin/uv`
- Ensure `uv` is in your PATH or use the full path to the `uv` executable

## Available Tools

Every tool takes `child_uid` (from `list_children`) except `list_children` itself.
Each tool's full parameter documentation is exposed to Claude through its MCP schema;
the tables below summarize them.

**Times and dates**
- Datetimes are ISO strings such as `"2026-01-30T14:30:00"`. Times without an offset are
  interpreted in your `HUCKLEBERRY_TIMEZONE`; add `Z` or an offset (e.g. `"2026-01-30T14:30:00Z"`) to override.
- Optional `timestamp` / `start_time` arguments default to "now", so past events can be logged retroactively.
- History tools take `start_date` / `end_date` as `YYYY-MM-DD`. Both are **inclusive**:
  `start_date="2026-01-30", end_date="2026-01-30"` returns that whole day.

**Timers**: sleep, breastfeeding, pumping, and activity timers follow
`idle → running ⇄ paused → completed/cancelled`. Calling an action that doesn't fit the
current state (e.g. pausing when nothing is running) returns a clear error;
`get_active_timers` shows the current state of all of them. Passing `start_time` to a
`start_*` tool while that timer is already running corrects its start time instead of erroring.

### Children & status

| Tool | What it does |
|---|---|
| `list_children` | List child profiles (uid, name, birth date) |
| `get_child_name` | Look up a child's name from a uid |
| `get_active_timers` | Show running/paused sleep, feeding, pump, and activity timers |

### Sleep

| Tool | Key parameters |
|---|---|
| `log_sleep` | `start_time`, and `end_time` **or** `duration_minutes`; optional `notes` |
| `start_sleep` | optional `start_time` |
| `pause_sleep` / `resume_sleep` / `cancel_sleep` | — |
| `complete_sleep` | optional corrected `start_time` / `end_time` |
| `get_sleep_history` | `start_date`, `end_date` (default: last 7 days) |

### Feeding

| Tool | Key parameters |
|---|---|
| `log_bottle_feeding` | `amount`, `bottle_type` (Formula, Breast Milk, Tube Feeding, Cow Milk, Goat Milk, Soy Milk, Other), `units` (oz/ml), `timestamp`, `notes` |
| `log_breastfeeding` | `start_time`, and per-side `left_duration_minutes` / `right_duration_minutes` **or** `end_time` + `last_side`; optional `notes` |
| `start_breastfeeding` | `side` (left/right), optional `start_time` |
| `pause_feeding` / `cancel_feeding` / `switch_feeding_side` | — |
| `resume_feeding` | optional `side` |
| `complete_feeding` | optional corrected `start_time` / `end_time` |
| `search_solid_foods` | `query` — searches Huckleberry's food catalog and your custom foods |
| `log_solids` | `foods` (list of names), `amount`, `reaction` (LOVED/MEH/HATED/ALLERGIC), `notes`, `timestamp`, `create_missing_foods` |
| `get_feeding_history` | `start_date`, `end_date` — breast, bottle, and solids entries, each tagged with `mode` |

### Pumping

| Tool | Key parameters |
|---|---|
| `log_pump` | `start_time`, `duration_minutes`, `total_amount` **or** `left_amount`/`right_amount`, `units`, `notes` |
| `start_pump` | optional `start_time` |
| `pause_pump` / `resume_pump` / `cancel_pump` | — |
| `complete_pump` | amounts as in `log_pump`, `units`, `notes`, optional `end_time` |
| `get_pump_history` | `start_date`, `end_date` |

### Diaper & potty

| Tool | Key parameters |
|---|---|
| `log_diaper` | `mode` (pee/poo/both/dry), `pee_amount`/`poo_amount` (little/medium/big), `color`, `consistency`, `diaper_rash`, `notes`, `timestamp` |
| `log_potty` | `how_it_happened` (wentPotty/accident/satButDry), plus the same fields as `log_diaper` except rash |
| `get_diaper_history` | `start_date`, `end_date` — includes potty events (`is_potty`) |

### Growth & health

| Tool | Key parameters |
|---|---|
| `log_growth` | `weight`, `height`, `head`, `units` (imperial/metric), `timestamp` |
| `get_latest_growth` | — |
| `get_growth_history` | `start_date`, `end_date` (default: last 30 days) |
| `log_temperature` | `temperature`, `units` (F/C), `notes`, `timestamp` |
| `list_medicines` | — |
| `log_medicine` | `medicine_name` (added automatically if new), `amount` + `units` (ml/oz/tsp/drops), `notes`, `timestamp` |
| `get_health_history` | `start_date`, `end_date`, optional `entry_type` (temperature/medication/growth) |

### Activities

Activities: `bath`, `tummyTime`, `storyTime`, `screenTime`, `skinToSkin`, `outdoorPlay`,
`indoorPlay`, `brushTeeth` (spaces and underscores are accepted, e.g. "tummy time").
Only one activity timer runs at a time.

| Tool | Key parameters |
|---|---|
| `log_activity` | `activity`, `start_time`, `duration_minutes` **or** `end_time`, `notes` |
| `start_activity` | `activity`, optional `start_time` |
| `pause_activity` / `resume_activity` / `cancel_activity` | optional `activity` (defaults to the active one) |
| `complete_activity` | optional `activity`, `notes`, `end_time` |
| `switch_activity` | `activity` to switch the running timer to |
| `get_activity_history` | `start_date`, `end_date`, optional `activity` filter |

### Maintenance

| Tool | Key parameters |
|---|---|
| `repair_growth_units` | `dry_run` (default true). Converts imperial growth entries saved by earlier versions of this server to the format `huckleberry-api` 0.5 accepts (see Migration History) |

## Usage Examples

Once configured in Claude Desktop, you can interact with the server through natural conversation:

1. **List your children**:
   - "List my children"
   - "Show me all my kids"

2. **Track sleep**:
   - "Log a sleep session from 2pm to 4pm yesterday" (direct logging)
   - "Log that Alice slept for 90 minutes starting at 1pm today" (direct logging)
   - "Start a sleep session for Alice" (real-time timer)
   - "Alice is sleeping"
   - "Pause the sleep timer"
   - "Alice woke up, complete the sleep session"
   - "Show me sleep history for the last week"

3. **Track feeding**:
   - "Log a breastfeeding session from 2pm to 2:30pm on the left" (direct logging)
   - "Log breastfeeding: 10 minutes left, 15 minutes right, starting at 3pm" (direct logging)
   - "Start breastfeeding on the left side" (real-time timer)
   - "Switch to the right breast"
   - "Complete the feeding session"
   - "Show me today's feedings"

4. **Log diaper changes**:
   - "Log a diaper change with pee and poo"
   - "Log a wet diaper"
   - "Log a poopy diaper with loose yellow poo"
   - "Log a diaper change with medium poo and diaper rash"

5. **Track solids, pumping, health, and activities**:
   - "Log that Alice had banana and oatmeal for lunch, she loved it"
   - "Log a pumping session: 3 oz left, 2.5 oz right, 15 minutes"
   - "Log a temperature of 100.4 F" / "Log 2.5 ml of Tylenol"
   - "Start tummy time" / "Switch to story time" / "Done with the activity"
   - "What timers are running right now?"

6. **Track growth**:
   - "Log weight of 12.5 lbs"
   - "Log weight 12.5 lbs, height 24 inches, and head 16 inches"
   - "What are the latest growth measurements?"
   - "Show me growth history for the last month"

7. **View history**:
   - "Show me sleep history for last week"
   - "How many diaper changes today?"
   - "Show me all feedings from yesterday"

## Development

### Project Structure

```
src/huckleberry_mcp/
├── server.py          # FastMCP server instance and tool registration
├── auth.py            # Authentication + shared aiohttp session (lazy singleton)
├── utils.py           # Shared utilities (ISO datetime / date-range conversion)
└── tools/             # Tool implementations
    ├── children.py    # Child management tools
    ├── timers.py      # Timer state checks + get_active_timers
    ├── sleep.py       # Sleep tracking tools
    ├── feeding.py     # Breastfeeding, bottle, and solids tools
    ├── pump.py        # Pumping tools
    ├── diaper.py      # Diaper and potty tools
    ├── growth.py      # Growth measurement tools
    ├── health.py      # Temperature and medicine tools
    └── activity.py    # Activity tools
```

### Adding New Tools

To add a new tool:

1. Add an async function to the appropriate module in `tools/`
2. Register it in that module's `register_*_tools(mcp)` function
3. Add comprehensive docstring (used for schema generation)
4. Use type hints for parameter validation
5. Register the module in `server.py` if creating a new module
6. `await` every `huckleberry-api` call - the library is fully async

Wrap each tool in `@tool_errors("<action>")` (from `tools/errors.py`) instead of writing
try/except: input errors (`ValueError`) reach the caller unchanged, and anything else is
reported as `Failed to <action>: <cause>`. Use `health=True` for tools that write health data.

Example:
```python
@tool_errors("do my thing")
async def my_new_tool(child_uid: str, data: str) -> Dict[str, Any]:
    """Tool description here.

    Args:
        child_uid: The child's unique identifier
        data: Some data parameter

    Returns:
        Status message and data
    """
    await validate_child_uid(child_uid)
    api = await get_authenticated_api()
    # Implementation...
    return {"success": True, "message": "Done"}
```

### Running Tests

CI (`.github/workflows/ci.yml`) runs all of these on Linux and macOS for every PR, checks a
plain `pip install`, and weekly re-runs the tests against the newest `huckleberry-api`
release (ignoring the version pin) to catch breaking changes early.

```bash
uv sync --extra dev
uv run ruff check src tests      # lint
uv run mypy                      # type check against huckleberry-api's type hints
uv run pytest -q                 # tests
```

Notable test suites:
- `tests/test_timer_state_machine.py` - Hypothesis drives random sequences of timer
  actions and checks every step against a model of valid transitions
- `tests/test_properties.py` - property tests for timezones/DST, date ranges and units
- `tests/test_schema_snapshot.py` - fails if any tool's MCP interface changes. If the
  change is intended: `UPDATE_SNAPSHOTS=1 uv run pytest tests/test_schema_snapshot.py`

Tests run the real `huckleberry-api` library against an in-memory Firestore fake
(`tests/fake_firestore.py`), so they catch mismatches with the library's API and data
model without touching a real account.

```bash
uv sync --extra dev
```

```bash
# Run all tests
uv run pytest tests/ -v

# Run specific test file
uv run pytest tests/test_sleep.py -v

# Run with coverage
uv run pytest tests/ --cov=huckleberry_mcp --cov-report=html
```

### Dependencies

- `fastmcp>=2.0.0,<3.0.0` - FastMCP framework for MCP server implementation
- `huckleberry-api>=0.5.2,<0.6` - Huckleberry API client library (async, Python 3.14+)
- `aiohttp>=3.10.0` - HTTP session shared with the API client
- `python-dotenv>=1.0.0` - Environment variable management

## Implementation Notes

- Every tool goes through `huckleberry-api`'s public methods; the server no longer writes Firestore documents directly.
- The library ignores invalid timer transitions without reporting them, so timer tools read the current timer state first and return a clear error instead.
- The library's history readers stop at the first stored entry they can't parse and return a shortened list without any error. History tools detect this, re-read the range entry by entry, and return every readable entry plus a final `{"warning": ..., "skipped": [...]}` item naming the unreadable ones.
- Durations are stored in seconds and shown in minutes; times are shown in your configured timezone.
- The server starts successfully even with invalid credentials, returning helpful errors when tools are called.

## Troubleshooting

### Authentication Errors

If you see authentication errors when calling tools:

1. Verify your credentials are correct in the Claude Desktop config
2. Ensure your Huckleberry account is active and you can log in via the app
3. Check that the timezone is valid (e.g., "America/New_York", "Europe/London")
4. The server will start successfully but authentication happens when you call a tool

### Server Not Appearing in Claude Desktop

1. Verify the configuration file path is correct for your OS
2. Check that the `--directory` path is absolute and correct
3. On macOS with Anaconda, use full path to uv: `/Users/your-username/anaconda3/bin/uv`
4. Restart Claude Desktop after making config changes
5. Check the Claude Desktop logs for error messages
6. Ensure `uv` is installed and accessible

### Server Fails to Start

If you see "Failed to spawn process: No such file or directory":

1. The `uv` command is not found - specify the full path to the `uv` executable
2. On macOS, find uv with: `which uv` or check `/Users/your-username/anaconda3/bin/uv`
3. Update the `command` field in your config to use the absolute path

### Tools Not Working

1. Make sure you've listed children first to get valid child UIDs
2. Verify the child UID is correct when using tools
3. Use `get_active_timers` to see what's running before pausing/completing a timer
4. Review error messages for specific validation issues (invalid colors, amounts, etc.)

## Security Considerations

- Never commit your `.env` file or credentials to version control
- Store credentials only in environment variables or Claude Desktop config
- The `.gitignore` file excludes `.env` files by default
- Credentials are never logged by the server
- All API communication uses HTTPS

## Contributing

This is a personal project, but suggestions and bug reports are welcome!

## License

MIT License - See LICENSE file for details

## Acknowledgments

- Built with the [Model Context Protocol](https://modelcontextprotocol.io/)
- Uses the [py-huckleberry-api](https://github.com/Woyken/py-huckleberry-api) Python library
- Powered by Claude from Anthropic

## Migration History

### huckleberry-api 0.5 upgrade

- Upgraded `huckleberry-api` from 0.1.18 to 0.5.2 (async API). **Python 3.14+ is now required.**
- New tools: pumping, activities, potty, solids, temperature, medicine, `get_active_timers`.
- History `end_date` is now inclusive (previously exclusive).
- `log_bottle_feeding` accepts the app's bottle types; `"Mixed"` is no longer accepted.
- `log_sleep`, `log_bottle_feeding`, and `log_breastfeeding` no longer return `interval_id`.
- `get_feeding_history` now includes bottle and solids entries (each with a `mode` field) and no longer returns `is_multi_entry`.
  `left_duration_minutes` / `right_duration_minutes` are always present (None for non-breast entries).
- `switch_feeding_side` on a paused session keeps it paused (the library would otherwise resume it).
- `log_activity` refuses to log an activity whose timer is currently running (the library would discard the live timer).
- An activity's saved duration runs from start to completion; paused time is not subtracted (same as the app).
- Imperial growth is stored the way the app stores it: weight as decimal pounds under
  `lbs.oz` (6 lb 3 oz = 6.1875) and height as decimal **feet** under `ft.in` (18.5 in =
  1.5417). The tools still take and return inches, converting internally; readings now
  report units as `lb`/`in`/`kg`/`cm` and include a `weight_display` like "6 lb 3 oz".
  Earlier versions of this server saved imperial growth as `lbs` / `in` (pounds / inches).
  The app displays those correctly, but `huckleberry-api` 0.5 only accepts the app's own
  `lbs.oz` / `ft.in` codes and rejects the rest: for a child with such an entry,
  `log_growth`, `log_temperature` and `log_medicine` fail and those entries are missing
  from history. If you logged imperial growth with an earlier version, ask Claude to
  "run repair_growth_units": it does a dry run first, then converts the entries when you
  confirm. Measurements stay the same; only the format changes (inches stored as feet).

### v0.2.0 - FastMCP Migration (2026-01-31)

Migrated from raw MCP SDK to FastMCP framework:
- Reduced server.py from 442 to 47 lines
- Eliminated manual schema definitions (270+ lines)
- Consolidated duplicated timestamp utilities
- Preserved lazy authentication pattern
- Maintained all existing functionality

All existing tools and features remain unchanged for end users.

## Support

For issues with:
- **This MCP server**: Open an issue in this repository
- **The Huckleberry API library**: See [py-huckleberry-api](https://github.com/Woyken/py-huckleberry-api)
- **Huckleberry app**: Contact Huckleberry support
- **Claude Desktop**: See [Anthropic documentation](https://docs.anthropic.com/)
