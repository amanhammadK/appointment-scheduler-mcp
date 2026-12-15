# appointment-scheduler-mcp (`slot-mcp`)

Timezone-aware free/busy interval solver, conflict detector, and RFC 5545 `.ics` calendar MCP server backed by SQLite. Pure Python 3.10+ standard library with zero required third-party runtime dependencies.

## Features

- **Cross-timezone interval solver**: Expands each participant's recurring working hours in their IANA timezone (`zoneinfo`, with a built-in DST fallback table for environments without system tzdata), subtracts buffered busy blocks, intersects common availability, and ranks candidate slots by local time-of-day comfort, breathing room from adjacent meetings, clock alignment, and earliness.
- **Atomic SQLite bookings**: Uses `BEGIN IMMEDIATE` write transactions in WAL mode to verify conflicts and commit bookings or reschedules atomically.
- **RFC 5545 `.ics` import and export**: Supports line unfolding/folding (75-octet limit), TEXT escaping, `TZID` parameters, UTC timestamps, `VALUE=DATE` all-day events, `DURATION`, `TRANSP:TRANSPARENT` filtering, `ATTENDEE` matching, and `DAILY`/`WEEKLY` `RRULE` expansion.
- **Stdio JSON-RPC 2.0 MCP server**: Exposes 10 typed scheduling tools over stdin/stdout (`initialize`, `notifications/initialized`, `ping`, `tools/list`, `tools/call`) with JSON Schemas and MCP tool annotations (`readOnlyHint`, `destructiveHint`, `idempotentHint`, `openWorldHint`).
- **Standalone CLI (`slot-mcp`)**: Every server operation is also available as a scriptable CLI command with human-readable and `--json` output modes and predictable exit codes.

## Architecture

```text
  MCP Client (stdin/stdout JSON-RPC 2.0)       CLI User (slot-mcp <cmd>)
                 |                                        |
                 v                                        v
        +-----------------+                      +-----------------+
        |   mcp_server    |                      |       cli       |
        +--------+--------+                      +--------+--------+
                 |                                        |
                 +-------------------+--------------------+
                                     |
                                     v
                        +-------------------------+
                        |  store (SQLite + WAL)   |
                        |  BEGIN IMMEDIATE locks  |
                        +------+------------+-----+
                               |            |
                +--------------+            +--------------+
                v                                          v
    +-----------------------+                  +-----------------------+
    |   solver (intervals)  |                  |   ics (RFC 5545 I/O)  |
    |  merge/subtract/rank  |                  |  parse/RRULE/export   |
    +-----------+-----------+                  +-----------+-----------+
                |                                          |
                +--------------------+---------------------+
                                     |
                                     v
                         +-----------------------+
                         |   tz (zoneinfo + DST) |
                         +-----------------------+
```

## Installation

```bash
pip install git+https://github.com/amanhammadK/appointment-scheduler-mcp.git
```

On Windows systems without OS timezone data, you can optionally install `tzdata` for complete IANA coverage (built-in DST rules cover 70+ common IANA zones out of the box):

```bash
pip install "appointment-scheduler-mcp[tz] @ git+https://github.com/amanhammadK/appointment-scheduler-mcp.git"
```

## Quick Start (CLI)

Configure participants in different timezones, import an existing `.ics` schedule, find ranked openings, and book a slot:

```bash
# 1. Register participants with local working hours and buffer padding
slot-mcp --db team.db add-participant \
  --id alice --name "Alice Chen" --email alice@example.com \
  --tz America/New_York --hours 09:00-17:00 --days mon-fri --buffer-after 15

slot-mcp --db team.db add-participant \
  --id bob --name "Bob Weber" --email bob@example.com \
  --tz Europe/Berlin --hours 09:00-18:00 --days mon-fri

# 2. Import existing busy events from an RFC 5545 .ics file
slot-mcp --db team.db import-ics --file alice.ics --participant alice

# 3. Find top ranked 30-minute meeting slots across timezones
slot-mcp --db team.db find-slots \
  --attendees alice,bob \
  --from 2026-05-04T00:00:00Z --to 2026-05-05T00:00:00Z \
  --duration 30 --limit 3
```

Sample output:

```text
1. [score  94.4] 2026-05-04T14:00:00Z -> 2026-05-04T14:30:00Z (core local hours for all participants, 60+ min breathing room around neighboring events, starts on the hour)
     alice: 2026-05-04T10:00:00-04:00 -> 2026-05-04T10:30:00-04:00 (America/New_York)
     bob: 2026-05-04T16:00:00+02:00 -> 2026-05-04T16:30:00+02:00 (Europe/Berlin)
2. [score  92.1] 2026-05-04T14:30:00Z -> 2026-05-04T15:00:00Z (core local hours for all participants, 60+ min breathing room around neighboring events, starts on the half-hour)
     alice: 2026-05-04T10:30:00-04:00 -> 2026-05-04T11:00:00-04:00 (America/New_York)
     bob: 2026-05-04T16:30:00+02:00 -> 2026-05-04T17:00:00+02:00 (Europe/Berlin)
3. [score  90.0] 2026-05-04T15:00:00Z -> 2026-05-04T15:30:00Z (standard business hours, 60+ min breathing room around neighboring events, starts on the hour)
     alice: 2026-05-04T11:00:00-04:00 -> 2026-05-04T11:30:00-04:00 (America/New_York)
     bob: 2026-05-04T17:00:00+02:00 -> 2026-05-04T17:30:00+02:00 (Europe/Berlin)
```

Book, check conflicts, reschedule, cancel, and export `.ics`:

```bash
slot-mcp --db team.db book \
  --title "API Design Review" \
  --attendees alice,bob \
  --start 2026-05-04T14:00:00Z --duration 30 --tz America/New_York

slot-mcp --db team.db check-conflicts \
  --attendees alice --start 2026-05-04T14:35:00Z --end 2026-05-04T15:00:00Z

slot-mcp --db team.db export-ics --participant alice --out schedule.ics
```

## MCP Server Configuration

Run the stdio JSON-RPC 2.0 server with:

```bash
slot-mcp --db /path/to/calendar.db serve
```

Example MCP client configuration (`mcpServers`):

```json
{
  "mcpServers": {
    "appointment-scheduler": {
      "command": "slot-mcp",
      "args": ["--db", "/path/to/calendar.db", "serve"]
    }
  }
}
```

### Exposed MCP Tools

| Tool | Annotations | Purpose |
| --- | --- | --- |
| `upsert_participant` | `idempotentHint: true` | Create or update participant timezone, working hours, and buffers |
| `list_participants` | `readOnlyHint: true` | List all configured participants |
| `find_slots` | `readOnlyHint: true` | Compute ranked available slots across participants |
| `check_conflicts` | `readOnlyHint: true` | Check a proposed window against existing events and buffers |
| `book_slot` | `readOnlyHint: false` | Atomically book a meeting with conflict enforcement |
| `reschedule_event` | `readOnlyHint: false` | Atomically move an active event to a new time window |
| `cancel_event` | `destructiveHint: true` | Cancel an event so it no longer blocks availability |
| `list_events` | `readOnlyHint: true` | List events filtered by participant and time range |
| `import_ics` | `idempotentHint: true` | Parse and upsert RFC 5545 `.ics` events into SQLite |
| `export_ics` | `readOnlyHint: true` | Serialize matching events to RFC 5545 `.ics` text |

## CLI Reference

Global options (accepted before or after the subcommand):

- `--db PATH`: SQLite database path (defaults to `$SLOT_MCP_DB` or `./slot_mcp.db`)
- `--json`: Print structured JSON output
- `--version`: Print version and exit

| Subcommand | Key Flags | Description |
| --- | --- | --- |
| `serve` | `--db` | Start the stdio JSON-RPC 2.0 MCP server |
| `add-participant` | `--id`, `--name`, `--tz`, `--hours`, `--days`, `--buffer-before`, `--buffer-after`, `--email` | Create or update a participant |
| `list-participants` | `--json` | List configured participants |
| `find-slots` | `--attendees`, `--from`, `--to`, `--duration`, `--step`, `--buffer-before`, `--buffer-after`, `--limit`, `--ignore-working-hours` | Compute ranked open slots |
| `check-conflicts` | `--attendees`, `--start`, `--end`, `--tz`, `--buffer-before`, `--buffer-after` | Detect overlaps and buffer violations |
| `book` | `--title`, `--attendees`, `--start`, `--end` or `--duration`, `--tz`, `--location`, `--description`, `--allow-conflicts` | Book an event atomically |
| `reschedule` | `--id`, `--start`, `--end` or `--duration`, `--tz`, `--allow-conflicts` | Move an existing event |
| `cancel` | `--id`, `--reason` | Cancel an event |
| `list-events` | `--participant`, `--from`, `--to`, `--include-cancelled` | List stored events |
| `import-ics` | `--file` (or `-`), `--participant`, `--tz`, `--from`, `--to` | Import RFC 5545 `.ics` events |
| `export-ics` | `--participant`, `--from`, `--to`, `--include-cancelled`, `--out` | Export events as RFC 5545 `.ics` |

### Exit Codes

| Code | Meaning |
| --- | --- |
| `0` | Success (and no conflicts found for `check-conflicts`) |
| `1` | Validation, parsing, timezone, or missing resource error |
| `2` | CLI argument syntax error (`argparse`) |
| `3` | Scheduling conflict detected (`book`, `reschedule`, or `check-conflicts`) |

## Development and Testing

```bash
pip install -e ".[dev]"
ruff check src tests
ruff format --check src tests
pytest -q
```

## License

MIT License. See [LICENSE](LICENSE).
