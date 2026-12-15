"""Tests for RFC 5545 iCalendar (.ics) parsing, RRULE expansion, and export."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from slot_mcp.ics import (
    ICSParseError,
    escape_ics_text,
    export_ics,
    fold_ics_line,
    parse_ics,
    unescape_ics_text,
    unfold_ics_lines,
)
from slot_mcp.models import Event


def _utc(y: int, m: int, d: int, hh: int, mm: int = 0) -> datetime:
    return datetime(y, m, d, hh, mm, tzinfo=timezone.utc)


def test_folding_unfolding_and_text_escaping() -> None:
    original = "SUMMARY:" + "A" * 120
    folded = fold_ics_line(original, limit=75)
    for physical_line in folded.split("\r\n"):
        assert len(physical_line.encode("utf-8")) <= 75
    assert unfold_ics_lines(folded) == [original]

    raw_text = "Q2 Planning, Sprint; Part 1\\2\nLine 2"
    escaped = escape_ics_text(raw_text)
    assert unescape_ics_text(escaped) == raw_text


def test_parse_ics_tzid_duration_all_day_and_transparent() -> None:
    sample = "\r\n".join(
        [
            "BEGIN:VCALENDAR",
            "VERSION:2.0",
            "PRODID:-//Test//EN",
            "BEGIN:VEVENT",
            "UID:ny-sync@example.com",
            'DTSTART;TZID="America/New_York":20260715T100000',
            "DURATION:PT45M",
            "SUMMARY:Architecture\\, Review",
            "DESCRIPTION:Folded line ",
            " continuation text",
            "ATTENDEE;CN=Alice:mailto:alice@example.com",
            "END:VEVENT",
            "BEGIN:VEVENT",
            "UID:holiday@example.com",
            "DTSTART;VALUE=DATE:20260716",
            "SUMMARY:Company Holiday",
            "TRANSP:TRANSPARENT",
            "END:VEVENT",
            "END:VCALENDAR",
        ]
    )

    parsed = parse_ics(sample)
    assert len(parsed) == 2

    first = parsed[0]
    assert first.uid == "ny-sync@example.com"
    assert first.title == "Architecture, Review"
    assert first.description == "Folded line continuation text"
    # July 15 is EDT (UTC-4), so 10:00 EDT == 14:00 UTC
    assert first.start == _utc(2026, 7, 15, 14, 0)
    assert first.end == _utc(2026, 7, 15, 14, 45)
    assert first.attendees == ("alice@example.com",)
    assert not first.transparent

    second = parsed[1]
    assert second.uid == "holiday@example.com"
    assert second.transparent is True
    assert (second.end - second.start).total_seconds() == 86400


def test_parse_ics_rrule_weekly_expansion() -> None:
    sample = "\n".join(
        [
            "BEGIN:VCALENDAR",
            "VERSION:2.0",
            "BEGIN:VEVENT",
            "UID:standup@example.com",
            "DTSTART;TZID=UTC:20260504T090000",
            "DURATION:PT30M",
            "RRULE:FREQ=WEEKLY;BYDAY=MO,WE;COUNT=4",
            "SUMMARY:Team Standup",
            "END:VEVENT",
            "END:VCALENDAR",
        ]
    )

    events = parse_ics(sample, window_end=_utc(2026, 5, 31, 0, 0))
    assert len(events) == 4
    assert [e.start for e in events] == [
        _utc(2026, 5, 4, 9, 0),  # Mon
        _utc(2026, 5, 6, 9, 0),  # Wed
        _utc(2026, 5, 11, 9, 0),  # Mon
        _utc(2026, 5, 13, 9, 0),  # Wed
    ]
    assert len({e.uid for e in events}) == 4


def test_export_ics_roundtrip() -> None:
    ev = Event(
        id="evt_rt1",
        uid="evt_rt1@slot-mcp",
        title="Release Sync; v1.0, Go/No-Go",
        start=_utc(2026, 5, 4, 14, 0),
        end=_utc(2026, 5, 4, 15, 0),
        timezone="UTC",
        attendees=("alice@example.com", "bob@example.com"),
        description="Review checklist\nand rollback steps",
        location="Room 4B, HQ",
    )
    rendered = export_ics([ev])
    assert "BEGIN:VCALENDAR\r\n" in rendered
    assert "END:VCALENDAR\r\n" in rendered

    reparsed = parse_ics(rendered)
    assert len(reparsed) == 1
    out = reparsed[0]
    assert out.uid == ev.uid
    assert out.title == ev.title
    assert out.start == ev.start
    assert out.end == ev.end
    assert out.description == ev.description
    assert out.location == ev.location
    assert out.attendees == ("alice@example.com", "bob@example.com")


@pytest.mark.parametrize(
    "bad_ics",
    [
        "",
        "NOT A CALENDAR",
        "BEGIN:VCALENDAR\nBEGIN:VEVENT\nSUMMARY:Missing Start\nEND:VEVENT\nEND:VCALENDAR",
        (
            "BEGIN:VCALENDAR\nBEGIN:VEVENT\n"
            "DTSTART:20260504T120000Z\nDTEND:20260504T110000Z\n"
            "END:VEVENT\nEND:VCALENDAR"
        ),
        "BEGIN:VCALENDAR\nBEGIN:VEVENT\nDTSTART:20260504T100000Z\nEND:VCALENDAR",
    ],
)
def test_parse_ics_rejects_malformed_inputs(bad_ics: str) -> None:
    with pytest.raises(ICSParseError):
        parse_ics(bad_ics)
