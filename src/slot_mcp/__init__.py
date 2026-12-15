"""Timezone-aware free/busy interval solver, conflict detector, and RFC 5545 .ics MCP server."""

from __future__ import annotations

__version__ = "0.1.0"

from slot_mcp.ics import ICSParseError, ParsedICSEvent, export_ics, parse_ics
from slot_mcp.models import (
    CandidateSlot,
    Conflict,
    ConflictError,
    Event,
    Interval,
    NotFoundError,
    Participant,
    SchedulerError,
    WorkingHours,
)
from slot_mcp.solver import (
    detect_conflicts,
    expand_working_hours,
    find_slots,
    intersect_interval_sets,
    merge_intervals,
    subtract_intervals,
)
from slot_mcp.store import CalendarStore
from slot_mcp.tz import UnknownTimezoneError, parse_iso_datetime, resolve_timezone

__all__ = [
    "__version__",
    "CalendarStore",
    "CandidateSlot",
    "Conflict",
    "ConflictError",
    "Event",
    "ICSParseError",
    "Interval",
    "NotFoundError",
    "ParsedICSEvent",
    "Participant",
    "SchedulerError",
    "UnknownTimezoneError",
    "WorkingHours",
    "detect_conflicts",
    "expand_working_hours",
    "export_ics",
    "find_slots",
    "intersect_interval_sets",
    "merge_intervals",
    "parse_ics",
    "parse_iso_datetime",
    "resolve_timezone",
    "subtract_intervals",
]
