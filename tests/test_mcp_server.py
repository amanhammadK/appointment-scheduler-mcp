"""End-to-end tests for the stdio JSON-RPC 2.0 MCP server."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from slot_mcp.mcp_server import (
    ERR_INVALID_PARAMS,
    ERR_INVALID_REQUEST,
    ERR_METHOD_NOT_FOUND,
    ERR_PARSE,
    PROTOCOL_VERSION,
    MCPServer,
)
from slot_mcp.store import CalendarStore


def _send_batch(server: MCPServer, messages: list[dict[str, Any] | str]) -> list[dict[str, Any]]:
    raw_lines = [m if isinstance(m, str) else json.dumps(m) for m in messages]
    stdin = io.StringIO("\n".join(raw_lines) + "\n")
    stdout = io.StringIO()
    server.serve(stdin=stdin, stdout=stdout)
    return [json.loads(line) for line in stdout.getvalue().splitlines() if line.strip()]


def test_mcp_handshake_ping_and_tools_list() -> None:
    store = CalendarStore(":memory:")
    server = MCPServer(store)

    responses = _send_batch(
        server,
        [
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {},
                    "clientInfo": {"name": "pytest-client", "version": "1.0.0"},
                },
            },
            {
                "jsonrpc": "2.0",
                "method": "notifications/initialized",
            },
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "ping",
            },
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/list",
            },
        ],
    )

    # Notification produces no response -> 3 responses for 4 input lines
    assert len(responses) == 3
    assert server.initialized is True

    init_res = responses[0]["result"]
    assert init_res["protocolVersion"] == PROTOCOL_VERSION
    assert init_res["serverInfo"]["name"] == "appointment-scheduler-mcp"
    assert "tools" in init_res["capabilities"]

    assert responses[1]["id"] == 2
    assert responses[1]["result"] == {}

    tools = responses[2]["result"]["tools"]
    tool_names = {t["name"] for t in tools}
    assert {
        "upsert_participant",
        "list_participants",
        "find_slots",
        "check_conflicts",
        "book_slot",
        "reschedule_event",
        "cancel_event",
        "list_events",
        "import_ics",
        "export_ics",
    }.issubset(tool_names)

    for tool in tools:
        assert tool["inputSchema"]["type"] == "object"
        assert "readOnlyHint" in tool["annotations"]
        assert "destructiveHint" in tool["annotations"]
    store.close()


def test_mcp_full_scheduling_workflow() -> None:
    store = CalendarStore(":memory:")
    server = MCPServer(store)

    ics_block = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:blocked-morning@corp\r\n"
        "DTSTART:20260504T130000Z\r\n"
        "DTEND:20260504T140000Z\r\n"
        "SUMMARY:Existing Standup\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )

    responses = _send_batch(
        server,
        [
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {
                    "name": "upsert_participant",
                    "arguments": {
                        "id": "alice",
                        "name": "Alice",
                        "timezone": "America/New_York",
                        "working_hours": "09:00-17:00",
                    },
                },
            },
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {
                    "name": "upsert_participant",
                    "arguments": {
                        "id": "bob",
                        "name": "Bob",
                        "timezone": "Europe/Berlin",
                        "working_hours": "09:00-18:00",
                    },
                },
            },
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {
                    "name": "import_ics",
                    "arguments": {"ics_content": ics_block, "participant_id": "alice"},
                },
            },
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {
                    "name": "find_slots",
                    "arguments": {
                        "attendees": ["alice", "bob"],
                        "window_start": "2026-05-04T00:00:00Z",
                        "window_end": "2026-05-05T00:00:00Z",
                        "duration_min": 30,
                        "limit": 5,
                    },
                },
            },
        ],
    )

    assert all(not r["result"]["isError"] for r in responses)
    slots = responses[3]["result"]["structuredContent"]["slots"]
    assert len(slots) >= 1
    # 13:00-14:00 UTC was blocked via ICS import, so top slot must start at >= 14:00 UTC
    for s in slots:
        assert s["start_utc"] >= "2026-05-04T14:00:00Z"

    chosen_start = slots[0]["start_utc"]
    chosen_end = slots[0]["end_utc"]

    # Book, verify conflicting book returns isError=True with CONFLICT code, then export .ics
    step2 = _send_batch(
        server,
        [
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {
                    "name": "book_slot",
                    "arguments": {
                        "title": "Design Review",
                        "attendees": ["alice", "bob"],
                        "start": chosen_start,
                        "end": chosen_end,
                    },
                },
            },
            {
                "jsonrpc": "2.0",
                "id": 6,
                "method": "tools/call",
                "params": {
                    "name": "book_slot",
                    "arguments": {
                        "title": "Conflicting Sync",
                        "attendees": ["bob"],
                        "start": chosen_start,
                        "duration_min": 30,
                    },
                },
            },
            {
                "jsonrpc": "2.0",
                "id": 7,
                "method": "tools/call",
                "params": {"name": "export_ics", "arguments": {"participant_id": "bob"}},
            },
        ],
    )

    assert step2[0]["result"]["isError"] is False
    booked_id = step2[0]["result"]["structuredContent"]["event"]["id"]

    assert step2[1]["result"]["isError"] is True
    assert step2[1]["result"]["structuredContent"]["code"] == "CONFLICT"

    exported_ics = step2[2]["result"]["structuredContent"]["ics"]
    assert "SUMMARY:Design Review" in exported_ics

    # Cancel booked event
    step3 = _send_batch(
        server,
        [
            {
                "jsonrpc": "2.0",
                "id": 8,
                "method": "tools/call",
                "params": {
                    "name": "cancel_event",
                    "arguments": {"event_id": booked_id, "reason": "No longer needed"},
                },
            }
        ],
    )
    assert step3[0]["result"]["isError"] is False
    assert step3[0]["result"]["structuredContent"]["event"]["status"] == "cancelled"
    store.close()


def test_mcp_protocol_error_codes() -> None:
    store = CalendarStore(":memory:")
    server = MCPServer(store)

    responses = _send_batch(
        server,
        [
            "{not valid json",
            {"jsonrpc": "1.0", "id": 1, "method": "ping"},
            {"jsonrpc": "2.0", "id": 2, "method": "nonexistent/method"},
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "unknown_tool", "arguments": {}},
            },
        ],
    )

    assert responses[0]["error"]["code"] == ERR_PARSE
    assert responses[1]["error"]["code"] == ERR_INVALID_REQUEST
    assert responses[2]["error"]["code"] == ERR_METHOD_NOT_FOUND
    assert responses[3]["error"]["code"] == ERR_INVALID_PARAMS
    store.close()


def test_mcp_subprocess_stdio_roundtrip(tmp_path: Path) -> None:
    db_file = tmp_path / "subproc.db"
    env = dict(os.environ)
    src_dir = str(Path(__file__).resolve().parent.parent / "src")
    env["PYTHONPATH"] = src_dir + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")

    payload = (
        "\n".join(
            [
                json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}),
                json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
                json.dumps({"jsonrpc": "2.0", "id": 2, "method": "ping"}),
                json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/list"}),
            ]
        )
        + "\n"
    )

    proc = subprocess.run(
        [sys.executable, "-m", "slot_mcp", "--db", str(db_file), "serve"],
        input=payload,
        text=True,
        capture_output=True,
        env=env,
        timeout=15,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    lines = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
    assert len(lines) == 3
    assert lines[0]["result"]["serverInfo"]["name"] == "appointment-scheduler-mcp"
    assert lines[1]["result"] == {}
    assert len(lines[2]["result"]["tools"]) == 10
