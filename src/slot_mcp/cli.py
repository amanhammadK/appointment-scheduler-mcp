"""Command-line interface for appointment-scheduler-mcp (``slot-mcp``)."""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Sequence
from datetime import timedelta
from pathlib import Path
from typing import Any

from slot_mcp import __version__
from slot_mcp.ics import ICSParseError
from slot_mcp.mcp_server import MCPServer
from slot_mcp.models import ConflictError, NotFoundError, SchedulerError
from slot_mcp.store import CalendarStore
from slot_mcp.tz import UnknownTimezoneError, parse_iso_datetime

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_CONFLICT = 3


def _default_db_path() -> str:
    return os.environ.get("SLOT_MCP_DB", "slot_mcp.db")


def _build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--db",
        default=argparse.SUPPRESS,
        help="Path to SQLite database file (default: $SLOT_MCP_DB or ./slot_mcp.db)",
    )
    common.add_argument(
        "--json",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Emit machine-readable JSON output",
    )

    parser = argparse.ArgumentParser(
        prog="slot-mcp",
        description=(
            "Timezone-aware free/busy interval solver, conflict detector, and RFC 5545 .ics "
            "calendar MCP server backed by SQLite."
        ),
    )
    parser.add_argument(
        "--db",
        default=_default_db_path(),
        help="Path to SQLite database file (default: $SLOT_MCP_DB or ./slot_mcp.db)",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        default=False,
        help="Emit machine-readable JSON output",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")

    sub = parser.add_subparsers(dest="command", required=True)

    # serve
    sub.add_parser(
        "serve",
        parents=[common],
        help="Run the stdio JSON-RPC 2.0 MCP server",
    )

    # add-participant
    p_add = sub.add_parser(
        "add-participant",
        parents=[common],
        help="Create or update a participant with timezone, working hours, and buffers",
    )
    p_add.add_argument("--id", required=True, help="Unique participant ID (e.g. alice)")
    p_add.add_argument("--name", required=True, help="Display name")
    p_add.add_argument("--email", default="", help="Optional email address")
    p_add.add_argument(
        "--tz",
        default="UTC",
        help="IANA timezone (e.g. America/New_York, Europe/London, Asia/Tokyo)",
    )
    p_add.add_argument(
        "--hours",
        default="09:00-17:00",
        help="Local working hours in HH:MM-HH:MM format (default: 09:00-17:00)",
    )
    p_add.add_argument(
        "--days",
        default="mon-fri",
        help="Working weekdays (e.g. mon-fri, mon,wed,fri)",
    )
    p_add.add_argument("--buffer-before", type=int, default=0, help="Buffer minutes before events")
    p_add.add_argument("--buffer-after", type=int, default=0, help="Buffer minutes after events")

    # list-participants
    sub.add_parser(
        "list-participants",
        parents=[common],
        help="List all configured participants",
    )

    # find-slots
    p_find = sub.add_parser(
        "find-slots",
        parents=[common],
        help="Find and rank available meeting slots across participants",
    )
    p_find.add_argument(
        "--attendees",
        required=True,
        help="Comma-separated participant IDs (e.g. alice,bob)",
    )
    p_find.add_argument(
        "--from", dest="window_start", required=True, help="Window start (ISO-8601)"
    )
    p_find.add_argument("--to", dest="window_end", required=True, help="Window end (ISO-8601)")
    p_find.add_argument("--duration", type=int, required=True, help="Duration in minutes")
    p_find.add_argument("--step", type=int, default=15, help="Slot step interval in minutes")
    p_find.add_argument("--buffer-before", type=int, default=0, help="Required buffer before slot")
    p_find.add_argument("--buffer-after", type=int, default=0, help="Required buffer after slot")
    p_find.add_argument("--limit", type=int, default=10, help="Maximum ranked slots to display")
    p_find.add_argument(
        "--tz",
        default="UTC",
        help="Default timezone for naive --from/--to timestamps",
    )
    p_find.add_argument(
        "--ignore-working-hours",
        action="store_true",
        help="Search across the entire window without working-hour restrictions",
    )

    # check-conflicts
    p_chk = sub.add_parser(
        "check-conflicts",
        parents=[common],
        help="Check whether a proposed time range overlaps existing events or buffers",
    )
    p_chk.add_argument("--attendees", required=True, help="Comma-separated participant IDs")
    p_chk.add_argument("--start", required=True, help="Proposed start (ISO-8601)")
    p_chk.add_argument("--end", required=True, help="Proposed end (ISO-8601)")
    p_chk.add_argument("--tz", default="UTC", help="Timezone for naive timestamps")
    p_chk.add_argument("--buffer-before", type=int, default=0)
    p_chk.add_argument("--buffer-after", type=int, default=0)

    # book
    p_book = sub.add_parser(
        "book",
        parents=[common],
        help="Book a meeting with an atomic SQLite conflict check",
    )
    p_book.add_argument("--title", required=True, help="Meeting title")
    p_book.add_argument("--attendees", required=True, help="Comma-separated participant IDs")
    p_book.add_argument("--start", required=True, help="Start time (ISO-8601)")
    p_book.add_argument("--end", help="End time (ISO-8601). Provide --end or --duration.")
    p_book.add_argument("--duration", type=int, help="Duration in minutes")
    p_book.add_argument(
        "--tz", default="UTC", help="Event display timezone / default for naive times"
    )
    p_book.add_argument("--description", default="", help="Optional description")
    p_book.add_argument("--location", default="", help="Optional location")
    p_book.add_argument("--buffer-before", type=int, default=0)
    p_book.add_argument("--buffer-after", type=int, default=0)
    p_book.add_argument(
        "--allow-conflicts",
        action="store_true",
        help="Force booking even if conflicts exist",
    )

    # reschedule
    p_res = sub.add_parser(
        "reschedule",
        parents=[common],
        help="Atomically reschedule an existing active event",
    )
    p_res.add_argument("--id", required=True, help="Event ID")
    p_res.add_argument("--start", required=True, help="New start time (ISO-8601)")
    p_res.add_argument("--end", help="New end time (ISO-8601)")
    p_res.add_argument("--duration", type=int, help="New duration in minutes")
    p_res.add_argument("--tz", help="Optional updated timezone")
    p_res.add_argument("--allow-conflicts", action="store_true")

    # cancel
    p_can = sub.add_parser(
        "cancel",
        parents=[common],
        help="Cancel an existing event",
    )
    p_can.add_argument("--id", required=True, help="Event ID")
    p_can.add_argument("--reason", default="", help="Optional cancellation reason")

    # list-events
    p_list = sub.add_parser(
        "list-events",
        parents=[common],
        help="List stored calendar events",
    )
    p_list.add_argument("--participant", help="Filter by participant ID")
    p_list.add_argument("--from", dest="window_start", help="Window start (ISO-8601)")
    p_list.add_argument("--to", dest="window_end", help="Window end (ISO-8601)")
    p_list.add_argument("--include-cancelled", action="store_true")

    # import-ics
    p_imp = sub.add_parser(
        "import-ics",
        parents=[common],
        help="Import events from an RFC 5545 .ics file (or stdin with --file -)",
    )
    p_imp.add_argument("--file", required=True, help="Path to .ics file or '-' for stdin")
    p_imp.add_argument("--participant", help="Participant ID to associate imported events with")
    p_imp.add_argument("--tz", default="UTC", help="Default timezone for floating .ics times")
    p_imp.add_argument("--from", dest="window_start", help="Lower bound for RRULE expansion")
    p_imp.add_argument("--to", dest="window_end", help="Upper bound for RRULE expansion")

    # export-ics
    p_exp = sub.add_parser(
        "export-ics",
        parents=[common],
        help="Export stored events as an RFC 5545 .ics calendar",
    )
    p_exp.add_argument("--participant", help="Filter by participant ID")
    p_exp.add_argument("--from", dest="window_start", help="Window start (ISO-8601)")
    p_exp.add_argument("--to", dest="window_end", help="Window end (ISO-8601)")
    p_exp.add_argument("--include-cancelled", action="store_true")
    p_exp.add_argument("--out", help="Write .ics output to file instead of stdout")

    return parser


def _split_csv(value: str) -> list[str]:
    return [item.strip() for item in value.split(",") if item.strip()]


def _emit(payload: dict[str, Any], as_json: bool, text_lines: list[str]) -> None:
    if as_json:
        print(json.dumps(payload, indent=2))
    else:
        for line in text_lines:
            print(line)


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    as_json = bool(args.json)

    store = CalendarStore(args.db)
    try:
        if args.command == "serve":
            MCPServer(store).serve()
            return EXIT_OK

        if args.command == "add-participant":
            p = store.upsert_participant(
                participant_id=args.id,
                name=args.name,
                timezone_name=args.tz,
                email=args.email,
                working_hours=args.hours,
                working_days=args.days,
                buffer_before_min=args.buffer_before,
                buffer_after_min=args.buffer_after,
            )
            _emit(
                {"participant": p.to_dict()},
                as_json,
                [
                    f"Saved participant {p.id} ({p.name})",
                    f"  Timezone: {p.timezone}",
                    f"  Hours:    {p.working_hours.start_str}-{p.working_hours.end_str} "
                    f"({p.working_hours.days_str})",
                    f"  Buffers:  before={p.buffer_before_min}m after={p.buffer_after_min}m",
                ],
            )
            return EXIT_OK

        if args.command == "list-participants":
            items = store.list_participants()
            lines = (
                [
                    f"{p.id:16s}  {p.timezone:20s}  "
                    f"{p.working_hours.start_str}-{p.working_hours.end_str} "
                    f"({p.working_hours.days_str})  "
                    f"buf={p.buffer_before_min}/{p.buffer_after_min}m  {p.name}"
                    for p in items
                ]
                if items
                else ["No participants configured."]
            )
            _emit(
                {"count": len(items), "participants": [p.to_dict() for p in items]}, as_json, lines
            )
            return EXIT_OK

        if args.command == "find-slots":
            w_start = parse_iso_datetime(args.window_start, default_tz=args.tz)
            w_end = parse_iso_datetime(args.window_end, default_tz=args.tz)
            slots = store.find_slots(
                attendees=_split_csv(args.attendees),
                window_start=w_start,
                window_end=w_end,
                duration_min=args.duration,
                step_min=args.step,
                buffer_before_min=args.buffer_before,
                buffer_after_min=args.buffer_after,
                limit=args.limit,
                respect_working_hours=not args.ignore_working_hours,
            )
            lines: list[str] = []
            if not slots:
                lines.append("No available slots found in the requested window.")
            else:
                for idx, s in enumerate(slots, start=1):
                    d = s.to_dict()
                    lines.append(
                        f"{idx}. [score {d['score']:5.1f}] {d['start_utc']} -> {d['end_utc']} "
                        f"({', '.join(d['reasons'])})"
                    )
                    for pid, local_str in d["local_times"].items():
                        lines.append(f"     {pid}: {local_str}")
            _emit({"count": len(slots), "slots": [s.to_dict() for s in slots]}, as_json, lines)
            return EXIT_OK

        if args.command == "check-conflicts":
            start = parse_iso_datetime(args.start, default_tz=args.tz)
            end = parse_iso_datetime(args.end, default_tz=args.tz)
            conflicts = store.check_conflicts(
                attendees=_split_csv(args.attendees),
                start=start,
                end=end,
                buffer_before_min=args.buffer_before,
                buffer_after_min=args.buffer_after,
            )
            payload = {
                "has_conflicts": bool(conflicts),
                "count": len(conflicts),
                "conflicts": [c.to_dict() for c in conflicts],
            }
            if not conflicts:
                _emit(payload, as_json, ["No conflicts detected."])
                return EXIT_OK
            lines = [f"Detected {len(conflicts)} conflict(s):"]
            for c in conflicts:
                d = c.to_dict()
                lines.append(
                    f"  - {d['participant_id']}: {d['title']} ({d['event_id']}) "
                    f"[{d['buffered_start_utc']} -> {d['buffered_end_utc']}], "
                    f"overlap {d['overlap_minutes']}m"
                )
            _emit(payload, as_json, lines)
            return EXIT_CONFLICT

        if args.command == "book":
            start = parse_iso_datetime(args.start, default_tz=args.tz)
            if args.end:
                end = parse_iso_datetime(args.end, default_tz=args.tz)
            elif args.duration:
                end = start + timedelta(minutes=args.duration)
            else:
                raise ValueError("Provide either --end or --duration when booking")
            ev = store.book_slot(
                title=args.title,
                attendees=_split_csv(args.attendees),
                start=start,
                end=end,
                timezone_name=args.tz,
                description=args.description,
                location=args.location,
                buffer_before_min=args.buffer_before,
                buffer_after_min=args.buffer_after,
                allow_conflicts=args.allow_conflicts,
            )
            d = ev.to_dict()
            _emit(
                {"event": d},
                as_json,
                [
                    f"Booked {d['id']}: {d['title']}",
                    f"  UTC:       {d['start_utc']} -> {d['end_utc']}",
                    f"  Local:     {d['start_local']} -> {d['end_local']} ({d['timezone']})",
                    f"  Attendees: {', '.join(d['attendees'])}",
                ],
            )
            return EXIT_OK

        if args.command == "reschedule":
            existing = store.get_event(args.id)
            tz_name = args.tz or existing.timezone
            start = parse_iso_datetime(args.start, default_tz=tz_name)
            if args.end:
                end = parse_iso_datetime(args.end, default_tz=tz_name)
            elif args.duration:
                end = start + timedelta(minutes=args.duration)
            else:
                end = start + (existing.end - existing.start)
            updated = store.reschedule_event(
                event_id=args.id,
                new_start=start,
                new_end=end,
                timezone_name=args.tz,
                allow_conflicts=args.allow_conflicts,
            )
            d = updated.to_dict()
            _emit(
                {"event": d},
                as_json,
                [
                    f"Rescheduled {d['id']}: {d['title']}",
                    f"  UTC:   {d['start_utc']} -> {d['end_utc']}",
                    f"  Local: {d['start_local']} -> {d['end_local']} ({d['timezone']})",
                ],
            )
            return EXIT_OK

        if args.command == "cancel":
            cancelled = store.cancel_event(args.id, reason=args.reason)
            d = cancelled.to_dict()
            _emit(
                {"event": d},
                as_json,
                [f"Cancelled {d['id']}: {d['title']} (status={d['status']})"],
            )
            return EXIT_OK

        if args.command == "list-events":
            w_start = parse_iso_datetime(args.window_start) if args.window_start else None
            w_end = parse_iso_datetime(args.window_end) if args.window_end else None
            events = store.list_events(
                participant_id=args.participant,
                window_start=w_start,
                window_end=w_end,
                include_cancelled=args.include_cancelled,
            )
            lines = (
                [
                    f"{e.id}  [{e.status:9s}]  "
                    f"{e.to_dict()['start_utc']} -> {e.to_dict()['end_utc']}  "
                    f"({','.join(e.attendees)})  {e.title}"
                    for e in events
                ]
                if events
                else ["No events found."]
            )
            _emit({"count": len(events), "events": [e.to_dict() for e in events]}, as_json, lines)
            return EXIT_OK

        if args.command == "import-ics":
            if args.file == "-":
                ics_text = sys.stdin.read()
            else:
                path = Path(args.file)
                if not path.is_file():
                    raise FileNotFoundError(f"ICS file not found: {args.file}")
                ics_text = path.read_text(encoding="utf-8")
            w_start = (
                parse_iso_datetime(args.window_start, default_tz=args.tz)
                if args.window_start
                else None
            )
            w_end = (
                parse_iso_datetime(args.window_end, default_tz=args.tz) if args.window_end else None
            )
            result = store.import_ics(
                ics_text=ics_text,
                participant_id=args.participant,
                default_timezone=args.tz,
                window_start=w_start,
                window_end=w_end,
            )
            _emit(
                result,
                as_json,
                [
                    f"Imported {result['imported_count']} event(s) "
                    f"(skipped transparent: {result['skipped_transparent']})."
                ],
            )
            return EXIT_OK

        if args.command == "export-ics":
            w_start = parse_iso_datetime(args.window_start) if args.window_start else None
            w_end = parse_iso_datetime(args.window_end) if args.window_end else None
            ics_text = store.export_ics(
                participant_id=args.participant,
                window_start=w_start,
                window_end=w_end,
                include_cancelled=args.include_cancelled,
            )
            if args.out:
                Path(args.out).write_text(ics_text, encoding="utf-8", newline="")
                _emit({"written_to": args.out}, as_json, [f"Exported iCalendar to {args.out}"])
            elif as_json:
                print(json.dumps({"ics": ics_text}, indent=2))
            else:
                sys.stdout.write(ics_text)
            return EXIT_OK

        return EXIT_ERROR
    except ConflictError as exc:
        if as_json:
            print(
                json.dumps(
                    {
                        "error": str(exc),
                        "code": "CONFLICT",
                        "conflicts": [c.to_dict() for c in exc.conflicts],
                    },
                    indent=2,
                )
            )
        else:
            print(f"Error: {exc}", file=sys.stderr)
        return EXIT_CONFLICT
    except (
        NotFoundError,
        SchedulerError,
        UnknownTimezoneError,
        ICSParseError,
        FileNotFoundError,
        ValueError,
    ) as exc:
        if as_json:
            print(json.dumps({"error": str(exc)}, indent=2))
        else:
            print(f"Error: {exc}", file=sys.stderr)
        return EXIT_ERROR
    finally:
        store.close()
