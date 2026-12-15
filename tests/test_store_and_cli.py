"""Tests for SQLite CalendarStore operations and the slot-mcp CLI."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from slot_mcp.cli import EXIT_CONFLICT, EXIT_ERROR, EXIT_OK, main
from slot_mcp.models import ConflictError, NotFoundError
from slot_mcp.store import CalendarStore


def _utc(y: int, m: int, d: int, hh: int, mm: int = 0) -> datetime:
    return datetime(y, m, d, hh, mm, tzinfo=timezone.utc)


def test_store_book_conflict_reschedule_cancel_lifecycle(tmp_path: Path) -> None:
    db = tmp_path / "cal.db"
    store = CalendarStore(db)
    store.upsert_participant(
        "alice", "Alice", timezone_name="America/New_York", buffer_after_min=15
    )
    store.upsert_participant("bob", "Bob", timezone_name="Europe/Berlin")

    # Book 14:00-15:00 UTC (10:00-11:00 EDT / 16:00-17:00 CEST)
    evt1 = store.book_slot(
        title="Kickoff",
        attendees=["alice", "bob"],
        start=_utc(2026, 5, 4, 14, 0),
        end=_utc(2026, 5, 4, 15, 0),
        timezone_name="America/New_York",
    )
    assert evt1.status == "confirmed"
    assert evt1.attendees == ("alice", "bob")

    # Overlapping booking (even inside Alice's 15m post-buffer at 15:05) must fail atomically
    with pytest.raises(ConflictError) as exc_info:
        store.book_slot(
            title="Clashing Call",
            attendees=["alice"],
            start=_utc(2026, 5, 4, 15, 5),
            end=_utc(2026, 5, 4, 15, 35),
        )
    assert len(exc_info.value.conflicts) == 1
    assert exc_info.value.conflicts[0].event_id == evt1.id

    # Reschedule evt1 forward by 30 minutes (no self-conflict)
    moved = store.reschedule_event(
        evt1.id,
        new_start=_utc(2026, 5, 4, 14, 30),
        new_end=_utc(2026, 5, 4, 15, 30),
    )
    assert moved.start == _utc(2026, 5, 4, 14, 30)

    # Cancel evt1 and verify slot is now free to book
    cancelled = store.cancel_event(evt1.id, reason="Moved to async doc")
    assert cancelled.status == "cancelled"
    assert "Moved to async doc" in cancelled.description

    with pytest.raises(ValueError):
        store.reschedule_event(evt1.id, _utc(2026, 5, 4, 16, 0), _utc(2026, 5, 4, 17, 0))

    rebooked = store.book_slot(
        title="Replacement Sync",
        attendees=["alice", "bob"],
        start=_utc(2026, 5, 4, 14, 30),
        end=_utc(2026, 5, 4, 15, 30),
    )
    assert rebooked.status == "confirmed"
    store.close()

    # Reopen from disk and verify persistence
    reopened = CalendarStore(db)
    assert len(reopened.list_participants()) == 2
    assert len(reopened.list_events()) == 1
    assert len(reopened.list_events(include_cancelled=True)) == 2
    reopened.close()


def test_store_import_ics_links_by_email_and_is_idempotent() -> None:
    store = CalendarStore(":memory:")
    store.upsert_participant("alice", "Alice", email="alice@example.com", timezone_name="UTC")

    ics_payload = "\r\n".join(
        [
            "BEGIN:VCALENDAR",
            "VERSION:2.0",
            "BEGIN:VEVENT",
            "UID:ext-100@corp",
            "DTSTART:20260504T100000Z",
            "DTEND:20260504T110000Z",
            "SUMMARY:Customer Call",
            "ATTENDEE:mailto:alice@example.com",
            "END:VEVENT",
            "BEGIN:VEVENT",
            "UID:ext-free@corp",
            "DTSTART:20260504T120000Z",
            "DTEND:20260504T130000Z",
            "SUMMARY:OOO Reminder",
            "TRANSP:TRANSPARENT",
            "END:VEVENT",
            "END:VCALENDAR",
        ]
    )

    first = store.import_ics(ics_payload)
    assert first["imported_count"] == 1
    assert first["skipped_transparent"] == 1

    # Re-importing same UID updates in place rather than duplicating
    second = store.import_ics(ics_payload)
    assert second["imported_count"] == 1
    assert len(store.list_events(participant_id="alice")) == 1

    conflicts = store.check_conflicts(
        ["alice"],
        _utc(2026, 5, 4, 10, 30),
        _utc(2026, 5, 4, 11, 30),
    )
    assert len(conflicts) == 1
    store.close()


def test_store_not_found_errors() -> None:
    store = CalendarStore(":memory:")
    with pytest.raises(NotFoundError):
        store.get_participant("nobody")
    with pytest.raises(NotFoundError):
        store.get_event("evt_missing")
    store.close()


def test_cli_end_to_end_json_and_exit_codes(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    db = str(tmp_path / "cli.db")

    # Add participants
    rc = main(
        [
            "--db",
            db,
            "--json",
            "add-participant",
            "--id",
            "alice",
            "--name",
            "Alice",
            "--tz",
            "America/New_York",
            "--hours",
            "09:00-17:00",
        ]
    )
    assert rc == EXIT_OK
    out = json.loads(capsys.readouterr().out)
    assert out["participant"]["timezone"] == "America/New_York"

    rc = main(
        [
            "add-participant",
            "--db",
            db,
            "--id",
            "bob",
            "--name",
            "Bob",
            "--tz",
            "Europe/London",
            "--hours",
            "09:00-17:00",
        ]
    )
    assert rc == EXIT_OK
    capsys.readouterr()

    # Find slots
    rc = main(
        [
            "--db",
            db,
            "--json",
            "find-slots",
            "--attendees",
            "alice,bob",
            "--from",
            "2026-05-04T00:00:00Z",
            "--to",
            "2026-05-05T00:00:00Z",
            "--duration",
            "30",
            "--limit",
            "3",
        ]
    )
    assert rc == EXIT_OK
    slots_res = json.loads(capsys.readouterr().out)
    assert slots_res["count"] == 3
    chosen = slots_res["slots"][0]

    # Book chosen slot
    rc = main(
        [
            "--db",
            db,
            "--json",
            "book",
            "--title",
            "Architecture Sync",
            "--attendees",
            "alice,bob",
            "--start",
            chosen["start_utc"],
            "--duration",
            "30",
        ]
    )
    assert rc == EXIT_OK
    booked = json.loads(capsys.readouterr().out)["event"]

    # Double-book -> EXIT_CONFLICT (3)
    rc = main(
        [
            "--db",
            db,
            "--json",
            "book",
            "--title",
            "Double Book",
            "--attendees",
            "alice",
            "--start",
            chosen["start_utc"],
            "--duration",
            "30",
        ]
    )
    assert rc == EXIT_CONFLICT
    err_payload = json.loads(capsys.readouterr().out)
    assert err_payload["code"] == "CONFLICT"

    # check-conflicts returns EXIT_CONFLICT (3)
    rc = main(
        [
            "--db",
            db,
            "check-conflicts",
            "--attendees",
            "bob",
            "--start",
            chosen["start_utc"],
            "--end",
            chosen["end_utc"],
        ]
    )
    assert rc == EXIT_CONFLICT
    capsys.readouterr()

    # Export to .ics file and re-import into a second DB
    ics_file = tmp_path / "out.ics"
    rc = main(["--db", db, "export-ics", "--out", str(ics_file)])
    assert rc == EXIT_OK
    capsys.readouterr()
    assert "BEGIN:VCALENDAR" in ics_file.read_text(encoding="utf-8")

    db2 = str(tmp_path / "cli2.db")
    main(["--db", db2, "add-participant", "--id", "alice", "--name", "Alice"])
    capsys.readouterr()
    rc = main(
        ["--db", db2, "--json", "import-ics", "--file", str(ics_file), "--participant", "alice"]
    )
    assert rc == EXIT_OK
    imp = json.loads(capsys.readouterr().out)
    assert imp["imported_count"] == 1

    # Cancel event
    rc = main(["--db", db, "--json", "cancel", "--id", booked["id"], "--reason", "Done"])
    assert rc == EXIT_OK
    assert json.loads(capsys.readouterr().out)["event"]["status"] == "cancelled"

    # Invalid timezone returns EXIT_ERROR (1)
    rc = main(
        [
            "--db",
            db,
            "--json",
            "add-participant",
            "--id",
            "bad",
            "--name",
            "Bad TZ",
            "--tz",
            "Invalid/Zone",
        ]
    )
    assert rc == EXIT_ERROR
    assert "error" in json.loads(capsys.readouterr().out)
