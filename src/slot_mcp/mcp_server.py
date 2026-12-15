"""Stdio JSON-RPC 2.0 Model Context Protocol (MCP) server for appointment-scheduler-mcp."""

from __future__ import annotations

import json
import sys
from datetime import timedelta
from typing import Any, TextIO

from slot_mcp import __version__
from slot_mcp.ics import ICSParseError
from slot_mcp.models import ConflictError, NotFoundError, SchedulerError
from slot_mcp.store import CalendarStore
from slot_mcp.tz import UnknownTimezoneError, parse_iso_datetime

PROTOCOL_VERSION = "2025-03-26"
SERVER_NAME = "appointment-scheduler-mcp"

# Standard JSON-RPC 2.0 error codes
ERR_PARSE = -32700
ERR_INVALID_REQUEST = -32600
ERR_METHOD_NOT_FOUND = -32601
ERR_INVALID_PARAMS = -32602
ERR_INTERNAL = -32603


TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "upsert_participant",
        "description": (
            "Create or update a participant with an IANA timezone, recurring working hours, "
            "and default pre/post meeting buffers."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "id": {"type": "string", "description": "Unique participant identifier"},
                "name": {"type": "string", "description": "Display name"},
                "timezone": {
                    "type": "string",
                    "default": "UTC",
                    "description": (
                        "IANA timezone (e.g. America/New_York, Europe/London, Asia/Tokyo)"
                    ),
                },
                "email": {"type": "string", "default": "", "description": "Optional email address"},
                "working_hours": {
                    "type": "string",
                    "default": "09:00-17:00",
                    "description": "Local working hours in HH:MM-HH:MM format",
                },
                "working_days": {
                    "type": "string",
                    "default": "mon-fri",
                    "description": "Comma-separated days or ranges (e.g. 'mon-fri', 'mon,wed,fri')",
                },
                "buffer_before_min": {
                    "type": "integer",
                    "minimum": 0,
                    "default": 0,
                    "description": "Default minutes of padding before each event",
                },
                "buffer_after_min": {
                    "type": "integer",
                    "minimum": 0,
                    "default": 0,
                    "description": "Default minutes of padding after each event",
                },
            },
            "required": ["id", "name"],
            "additionalProperties": False,
        },
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    },
    {
        "name": "list_participants",
        "description": (
            "List all configured participants, their timezones, working hours, and buffers."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
        "annotations": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    },
    {
        "name": "find_slots",
        "description": (
            "Find and rank available meeting slots across participants in different IANA "
            "timezones while respecting working hours, existing busy events, and buffers."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "attendees": {
                    "type": "array",
                    "items": {"type": "string"},
                    "minItems": 1,
                    "description": "List of participant IDs who must attend",
                },
                "window_start": {
                    "type": "string",
                    "description": "Search window start (ISO-8601 datetime)",
                },
                "window_end": {
                    "type": "string",
                    "description": "Search window end (ISO-8601 datetime)",
                },
                "duration_min": {
                    "type": "integer",
                    "minimum": 1,
                    "description": "Meeting duration in minutes",
                },
                "step_min": {
                    "type": "integer",
                    "minimum": 1,
                    "default": 15,
                    "description": "Grid interval in minutes between candidate start times",
                },
                "buffer_before_min": {
                    "type": "integer",
                    "minimum": 0,
                    "default": 0,
                    "description": "Required free minutes before the proposed meeting",
                },
                "buffer_after_min": {
                    "type": "integer",
                    "minimum": 0,
                    "default": 0,
                    "description": "Required free minutes after the proposed meeting",
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 100,
                    "default": 10,
                    "description": "Maximum number of ranked slots to return",
                },
                "respect_working_hours": {
                    "type": "boolean",
                    "default": True,
                    "description": "Restrict candidates to each participant's working hours",
                },
                "default_timezone": {
                    "type": "string",
                    "default": "UTC",
                    "description": "Timezone used if window timestamps omit an offset",
                },
            },
            "required": ["attendees", "window_start", "window_end", "duration_min"],
            "additionalProperties": False,
        },
        "annotations": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    },
    {
        "name": "check_conflicts",
        "description": (
            "Check whether a proposed time range conflicts with any attendee's confirmed "
            "events or buffer padding."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "attendees": {
                    "type": "array",
                    "items": {"type": "string"},
                    "minItems": 1,
                },
                "start": {"type": "string", "description": "Proposed start (ISO-8601)"},
                "end": {"type": "string", "description": "Proposed end (ISO-8601)"},
                "timezone": {
                    "type": "string",
                    "default": "UTC",
                    "description": "Timezone for naive start/end timestamps",
                },
                "buffer_before_min": {"type": "integer", "minimum": 0, "default": 0},
                "buffer_after_min": {"type": "integer", "minimum": 0, "default": 0},
            },
            "required": ["attendees", "start", "end"],
            "additionalProperties": False,
        },
        "annotations": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    },
    {
        "name": "book_slot",
        "description": (
            "Book a meeting with an atomic SQLite conflict check. Rejects overlapping bookings "
            "unless allow_conflicts is explicitly true."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "Meeting summary/title"},
                "attendees": {
                    "type": "array",
                    "items": {"type": "string"},
                    "minItems": 1,
                    "description": "List of participant IDs",
                },
                "start": {"type": "string", "description": "Start time (ISO-8601)"},
                "end": {
                    "type": "string",
                    "description": "End time (ISO-8601). Provide either end or duration_min.",
                },
                "duration_min": {
                    "type": "integer",
                    "minimum": 1,
                    "description": "Duration in minutes (used when end is omitted)",
                },
                "timezone": {
                    "type": "string",
                    "default": "UTC",
                    "description": "Display timezone and default for naive timestamps",
                },
                "description": {"type": "string", "default": ""},
                "location": {"type": "string", "default": ""},
                "buffer_before_min": {"type": "integer", "minimum": 0, "default": 0},
                "buffer_after_min": {"type": "integer", "minimum": 0, "default": 0},
                "allow_conflicts": {"type": "boolean", "default": False},
            },
            "required": ["title", "attendees", "start"],
            "additionalProperties": False,
        },
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": False,
            "openWorldHint": False,
        },
    },
    {
        "name": "reschedule_event",
        "description": (
            "Atomically move an existing active event to a new start/end window after checking "
            "for attendee conflicts."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "event_id": {"type": "string", "description": "ID of the event to reschedule"},
                "start": {"type": "string", "description": "New start time (ISO-8601)"},
                "end": {
                    "type": "string",
                    "description": "New end time (ISO-8601). Provide end or duration_min.",
                },
                "duration_min": {"type": "integer", "minimum": 1},
                "timezone": {"type": "string", "description": "Optional updated timezone"},
                "allow_conflicts": {"type": "boolean", "default": False},
            },
            "required": ["event_id", "start"],
            "additionalProperties": False,
        },
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": False,
            "openWorldHint": False,
        },
    },
    {
        "name": "cancel_event",
        "description": "Cancel an existing event so it no longer blocks participant availability.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "event_id": {"type": "string", "description": "ID of the event to cancel"},
                "reason": {
                    "type": "string",
                    "default": "",
                    "description": "Optional cancellation note",
                },
            },
            "required": ["event_id"],
            "additionalProperties": False,
        },
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": True,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    },
    {
        "name": "list_events",
        "description": "List stored calendar events filtered by participant and/or time window.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "participant_id": {"type": "string"},
                "window_start": {"type": "string"},
                "window_end": {"type": "string"},
                "include_cancelled": {"type": "boolean", "default": False},
            },
            "additionalProperties": False,
        },
        "annotations": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    },
    {
        "name": "import_ics",
        "description": "Parse and import RFC 5545 .ics calendar events into the SQLite store.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "ics_content": {
                    "type": "string",
                    "description": "Raw RFC 5545 VCALENDAR text",
                },
                "participant_id": {
                    "type": "string",
                    "description": "Optional participant ID to link imported events to",
                },
                "default_timezone": {"type": "string", "default": "UTC"},
                "window_start": {
                    "type": "string",
                    "description": "Optional lower bound for RRULE expansion (ISO-8601)",
                },
                "window_end": {
                    "type": "string",
                    "description": "Optional upper bound for RRULE expansion (ISO-8601)",
                },
            },
            "required": ["ics_content"],
            "additionalProperties": False,
        },
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    },
    {
        "name": "export_ics",
        "description": "Export stored events as an RFC 5545 .ics VCALENDAR document.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "participant_id": {"type": "string"},
                "window_start": {"type": "string"},
                "window_end": {"type": "string"},
                "include_cancelled": {"type": "boolean", "default": False},
            },
            "additionalProperties": False,
        },
        "annotations": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    },
]


def _jsonrpc_result(msg_id: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def _jsonrpc_error(
    msg_id: Any,
    code: int,
    message: str,
    data: Any | None = None,
) -> dict[str, Any]:
    err: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        err["data"] = data
    return {"jsonrpc": "2.0", "id": msg_id, "error": err}


def _tool_ok(payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "content": [{"type": "text", "text": json.dumps(payload, indent=2)}],
        "structuredContent": payload,
        "isError": False,
    }


def _tool_error(message: str, details: dict[str, Any] | None = None) -> dict[str, Any]:
    body: dict[str, Any] = {"error": message}
    if details:
        body.update(details)
    return {
        "content": [{"type": "text", "text": json.dumps(body, indent=2)}],
        "structuredContent": body,
        "isError": True,
    }


class MCPServer:
    """Stdio JSON-RPC 2.0 MCP server backed by ``CalendarStore``."""

    def __init__(self, store: CalendarStore) -> None:
        self.store = store
        self.initialized = False

    def handle_line(self, raw_line: str) -> dict[str, Any] | None:
        """Process one newline-delimited JSON-RPC message; return response dict or ``None``."""
        stripped = raw_line.strip()
        if not stripped:
            return None

        try:
            message = json.loads(stripped)
        except json.JSONDecodeError as exc:
            return _jsonrpc_error(None, ERR_PARSE, f"Parse error: {exc.msg}")

        if not isinstance(message, dict):
            return _jsonrpc_error(None, ERR_INVALID_REQUEST, "Request must be a JSON object")

        return self.handle_message(message)

    def handle_message(self, message: dict[str, Any]) -> dict[str, Any] | None:
        """Dispatch a parsed JSON-RPC 2.0 request or notification."""
        if message.get("jsonrpc") != "2.0":
            return _jsonrpc_error(
                message.get("id"),
                ERR_INVALID_REQUEST,
                "Invalid Request: 'jsonrpc' must be '2.0'",
            )

        method = message.get("method")
        if not isinstance(method, str) or not method:
            return _jsonrpc_error(
                message.get("id"),
                ERR_INVALID_REQUEST,
                "Invalid Request: 'method' must be a non-empty string",
            )

        is_notification = "id" not in message
        msg_id = message.get("id")
        params = message.get("params")
        if params is None:
            params = {}
        if not isinstance(params, dict):
            if is_notification:
                return None
            return _jsonrpc_error(msg_id, ERR_INVALID_PARAMS, "'params' must be an object")

        # Notifications produce no response
        if method == "notifications/initialized":
            self.initialized = True
            return None
        if method.startswith("notifications/"):
            return None
        if is_notification:
            return None

        try:
            if method == "initialize":
                client_version = params.get("protocolVersion", PROTOCOL_VERSION)
                return _jsonrpc_result(
                    msg_id,
                    {
                        "protocolVersion": (
                            client_version
                            if client_version in {"2024-11-05", "2025-03-26"}
                            else PROTOCOL_VERSION
                        ),
                        "capabilities": {"tools": {"listChanged": False}},
                        "serverInfo": {
                            "name": SERVER_NAME,
                            "version": __version__,
                        },
                    },
                )

            if method == "ping":
                return _jsonrpc_result(msg_id, {})

            if method == "tools/list":
                return _jsonrpc_result(msg_id, {"tools": TOOL_DEFINITIONS})

            if method == "tools/call":
                return self._handle_tool_call(msg_id, params)

            return _jsonrpc_error(msg_id, ERR_METHOD_NOT_FOUND, f"Method not found: {method}")
        except Exception as exc:  # pragma: no cover - safety net
            return _jsonrpc_error(msg_id, ERR_INTERNAL, f"Internal error: {exc}")

    def _handle_tool_call(self, msg_id: Any, params: dict[str, Any]) -> dict[str, Any]:
        tool_name = params.get("name")
        arguments = params.get("arguments", {})
        if not isinstance(tool_name, str) or not tool_name:
            return _jsonrpc_error(msg_id, ERR_INVALID_PARAMS, "Missing required 'name' parameter")
        if not isinstance(arguments, dict):
            return _jsonrpc_error(msg_id, ERR_INVALID_PARAMS, "'arguments' must be an object")

        dispatch = {
            "upsert_participant": self._tool_upsert_participant,
            "list_participants": self._tool_list_participants,
            "find_slots": self._tool_find_slots,
            "check_conflicts": self._tool_check_conflicts,
            "book_slot": self._tool_book_slot,
            "reschedule_event": self._tool_reschedule_event,
            "cancel_event": self._tool_cancel_event,
            "list_events": self._tool_list_events,
            "import_ics": self._tool_import_ics,
            "export_ics": self._tool_export_ics,
        }
        handler = dispatch.get(tool_name)
        if handler is None:
            return _jsonrpc_error(msg_id, ERR_INVALID_PARAMS, f"Unknown tool: {tool_name}")

        try:
            payload = handler(arguments)
            return _jsonrpc_result(msg_id, _tool_ok(payload))
        except ConflictError as exc:
            return _jsonrpc_result(
                msg_id,
                _tool_error(
                    str(exc),
                    {
                        "code": "CONFLICT",
                        "conflicts": [c.to_dict() for c in exc.conflicts],
                    },
                ),
            )
        except (
            NotFoundError,
            SchedulerError,
            UnknownTimezoneError,
            ICSParseError,
            ValueError,
            KeyError,
            TypeError,
        ) as exc:
            return _jsonrpc_result(msg_id, _tool_error(str(exc)))

    # ------------------------------------------------------------------
    # Tool Implementations
    # ------------------------------------------------------------------
    def _tool_upsert_participant(self, args: dict[str, Any]) -> dict[str, Any]:
        p = self.store.upsert_participant(
            participant_id=_req_str(args, "id"),
            name=_req_str(args, "name"),
            timezone_name=str(args.get("timezone", "UTC")),
            email=str(args.get("email", "")),
            working_hours=str(args.get("working_hours", "09:00-17:00")),
            working_days=args.get("working_days", "mon-fri"),
            buffer_before_min=int(args.get("buffer_before_min", 0)),
            buffer_after_min=int(args.get("buffer_after_min", 0)),
        )
        return {"participant": p.to_dict()}

    def _tool_list_participants(self, _args: dict[str, Any]) -> dict[str, Any]:
        items = [p.to_dict() for p in self.store.list_participants()]
        return {"count": len(items), "participants": items}

    def _tool_find_slots(self, args: dict[str, Any]) -> dict[str, Any]:
        attendees = _req_str_list(args, "attendees")
        default_tz = str(args.get("default_timezone", "UTC"))
        w_start = parse_iso_datetime(_req_str(args, "window_start"), default_tz=default_tz)
        w_end = parse_iso_datetime(_req_str(args, "window_end"), default_tz=default_tz)
        duration_min = _req_int(args, "duration_min")
        slots = self.store.find_slots(
            attendees=attendees,
            window_start=w_start,
            window_end=w_end,
            duration_min=duration_min,
            step_min=int(args.get("step_min", 15)),
            buffer_before_min=int(args.get("buffer_before_min", 0)),
            buffer_after_min=int(args.get("buffer_after_min", 0)),
            limit=int(args.get("limit", 10)),
            respect_working_hours=bool(args.get("respect_working_hours", True)),
        )
        return {"count": len(slots), "slots": [s.to_dict() for s in slots]}

    def _tool_check_conflicts(self, args: dict[str, Any]) -> dict[str, Any]:
        attendees = _req_str_list(args, "attendees")
        tz_name = str(args.get("timezone", "UTC"))
        start = parse_iso_datetime(_req_str(args, "start"), default_tz=tz_name)
        end = parse_iso_datetime(_req_str(args, "end"), default_tz=tz_name)
        conflicts = self.store.check_conflicts(
            attendees=attendees,
            start=start,
            end=end,
            buffer_before_min=int(args.get("buffer_before_min", 0)),
            buffer_after_min=int(args.get("buffer_after_min", 0)),
        )
        return {
            "has_conflicts": bool(conflicts),
            "count": len(conflicts),
            "conflicts": [c.to_dict() for c in conflicts],
        }

    def _tool_book_slot(self, args: dict[str, Any]) -> dict[str, Any]:
        title = _req_str(args, "title")
        attendees = _req_str_list(args, "attendees")
        tz_name = str(args.get("timezone", "UTC"))
        start = parse_iso_datetime(_req_str(args, "start"), default_tz=tz_name)
        if "end" in args and args["end"] is not None:
            end = parse_iso_datetime(str(args["end"]), default_tz=tz_name)
        elif "duration_min" in args and args["duration_min"] is not None:
            end = start + timedelta(minutes=int(args["duration_min"]))
        else:
            raise ValueError("Provide either 'end' or 'duration_min'")

        event = self.store.book_slot(
            title=title,
            attendees=attendees,
            start=start,
            end=end,
            timezone_name=tz_name,
            description=str(args.get("description", "")),
            location=str(args.get("location", "")),
            buffer_before_min=int(args.get("buffer_before_min", 0)),
            buffer_after_min=int(args.get("buffer_after_min", 0)),
            allow_conflicts=bool(args.get("allow_conflicts", False)),
        )
        return {"event": event.to_dict()}

    def _tool_reschedule_event(self, args: dict[str, Any]) -> dict[str, Any]:
        event_id = _req_str(args, "event_id")
        existing = self.store.get_event(event_id)
        tz_name = str(args.get("timezone") or existing.timezone)
        start = parse_iso_datetime(_req_str(args, "start"), default_tz=tz_name)
        if "end" in args and args["end"] is not None:
            end = parse_iso_datetime(str(args["end"]), default_tz=tz_name)
        elif "duration_min" in args and args["duration_min"] is not None:
            end = start + timedelta(minutes=int(args["duration_min"]))
        else:
            # Preserve existing duration when neither end nor duration_min is supplied
            end = start + (existing.end - existing.start)

        updated = self.store.reschedule_event(
            event_id=event_id,
            new_start=start,
            new_end=end,
            timezone_name=args.get("timezone"),
            allow_conflicts=bool(args.get("allow_conflicts", False)),
        )
        return {"event": updated.to_dict()}

    def _tool_cancel_event(self, args: dict[str, Any]) -> dict[str, Any]:
        event_id = _req_str(args, "event_id")
        reason = str(args.get("reason", ""))
        cancelled = self.store.cancel_event(event_id, reason=reason)
        return {"event": cancelled.to_dict()}

    def _tool_list_events(self, args: dict[str, Any]) -> dict[str, Any]:
        w_start = parse_iso_datetime(args["window_start"]) if args.get("window_start") else None
        w_end = parse_iso_datetime(args["window_end"]) if args.get("window_end") else None
        events = self.store.list_events(
            participant_id=args.get("participant_id"),
            window_start=w_start,
            window_end=w_end,
            include_cancelled=bool(args.get("include_cancelled", False)),
        )
        return {"count": len(events), "events": [e.to_dict() for e in events]}

    def _tool_import_ics(self, args: dict[str, Any]) -> dict[str, Any]:
        ics_content = _req_str(args, "ics_content")
        default_tz = str(args.get("default_timezone", "UTC"))
        w_start = (
            parse_iso_datetime(args["window_start"], default_tz=default_tz)
            if args.get("window_start")
            else None
        )
        w_end = (
            parse_iso_datetime(args["window_end"], default_tz=default_tz)
            if args.get("window_end")
            else None
        )
        return self.store.import_ics(
            ics_text=ics_content,
            participant_id=args.get("participant_id"),
            default_timezone=default_tz,
            window_start=w_start,
            window_end=w_end,
        )

    def _tool_export_ics(self, args: dict[str, Any]) -> dict[str, Any]:
        w_start = parse_iso_datetime(args["window_start"]) if args.get("window_start") else None
        w_end = parse_iso_datetime(args["window_end"]) if args.get("window_end") else None
        ics_text = self.store.export_ics(
            participant_id=args.get("participant_id"),
            window_start=w_start,
            window_end=w_end,
            include_cancelled=bool(args.get("include_cancelled", False)),
        )
        return {"ics": ics_text}

    def serve(self, stdin: TextIO | None = None, stdout: TextIO | None = None) -> None:
        """Run the blocking stdio JSON-RPC loop until EOF."""
        in_stream = stdin if stdin is not None else sys.stdin
        out_stream = stdout if stdout is not None else sys.stdout
        for line in in_stream:
            response = self.handle_line(line)
            if response is not None:
                out_stream.write(json.dumps(response) + "\n")
                out_stream.flush()


def _req_str(args: dict[str, Any], key: str) -> str:
    val = args.get(key)
    if not isinstance(val, str) or not val.strip():
        raise ValueError(f"Parameter {key!r} must be a non-empty string")
    return val


def _req_int(args: dict[str, Any], key: str) -> int:
    val = args.get(key)
    if isinstance(val, bool) or not isinstance(val, int):
        raise ValueError(f"Parameter {key!r} must be an integer")
    return val


def _req_str_list(args: dict[str, Any], key: str) -> list[str]:
    val = args.get(key)
    if not isinstance(val, list) or not val or not all(isinstance(x, str) for x in val):
        raise ValueError(f"Parameter {key!r} must be a non-empty list of strings")
    return val
