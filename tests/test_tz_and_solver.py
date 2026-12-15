"""Tests for timezone resolution, DST handling, interval math, and slot ranking."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from slot_mcp.models import Event, Interval, Participant, WorkingHours
from slot_mcp.solver import (
    detect_conflicts,
    expand_working_hours,
    find_slots,
    intersect_interval_sets,
    merge_intervals,
    subtract_intervals,
)
from slot_mcp.tz import (
    FALLBACK_ZONES,
    UnknownTimezoneError,
    parse_iso_datetime,
    resolve_timezone,
)


def _utc(y: int, m: int, d: int, hh: int, mm: int = 0) -> datetime:
    return datetime(y, m, d, hh, mm, tzinfo=timezone.utc)


def test_timezone_dst_summer_and_winter_offsets() -> None:
    ny = resolve_timezone("America/New_York")
    berlin = resolve_timezone("Europe/Berlin")
    sydney = resolve_timezone("Australia/Sydney")

    # Winter in Northern Hemisphere (EST = UTC-5, CET = UTC+1, AEDT = UTC+11)
    winter = _utc(2026, 1, 15, 12, 0)
    assert winter.astimezone(ny).utcoffset().total_seconds() == -5 * 3600
    assert winter.astimezone(berlin).utcoffset().total_seconds() == 1 * 3600
    assert winter.astimezone(sydney).utcoffset().total_seconds() == 11 * 3600

    # Summer in Northern Hemisphere (EDT = UTC-4, CEST = UTC+2, AEST = UTC+10)
    summer = _utc(2026, 7, 15, 12, 0)
    assert summer.astimezone(ny).utcoffset().total_seconds() == -4 * 3600
    assert summer.astimezone(berlin).utcoffset().total_seconds() == 2 * 3600
    assert summer.astimezone(sydney).utcoffset().total_seconds() == 10 * 3600


def test_fallback_rule_timezone_fold_disambiguation() -> None:
    # 2026-11-01 01:30 America/New_York occurs twice: EDT (-04:00) then EST (-05:00)
    ny_rule = FALLBACK_ZONES["America/New_York"]
    first = datetime(2026, 11, 1, 1, 30, tzinfo=ny_rule, fold=0)
    second = datetime(2026, 11, 1, 1, 30, tzinfo=ny_rule, fold=1)
    assert first.utcoffset().total_seconds() == -4 * 3600
    assert second.utcoffset().total_seconds() == -5 * 3600

    # Round-trip from UTC detects fold=1 on second pass
    utc_second = _utc(2026, 11, 1, 6, 30)
    local_second = utc_second.astimezone(ny_rule)
    assert local_second.hour == 1 and local_second.minute == 30 and local_second.fold == 1


def test_unknown_timezone_and_fixed_offset() -> None:
    fixed = resolve_timezone("+05:30")
    assert _utc(2026, 5, 1, 0, 0).astimezone(fixed).utcoffset().total_seconds() == 5.5 * 3600
    assert parse_iso_datetime("2026-05-01T10:00:00", default_tz="+02:00") == _utc(2026, 5, 1, 8, 0)

    with pytest.raises(UnknownTimezoneError):
        resolve_timezone("Mars/Olympus_Mons")


def test_interval_merge_subtract_intersect() -> None:
    raw = [
        Interval(_utc(2026, 5, 4, 14, 0), _utc(2026, 5, 4, 15, 0)),
        Interval(_utc(2026, 5, 4, 9, 0), _utc(2026, 5, 4, 10, 30)),
        Interval(_utc(2026, 5, 4, 10, 30), _utc(2026, 5, 4, 11, 0)),  # adjacent
        Interval(_utc(2026, 5, 4, 10, 0), _utc(2026, 5, 4, 12, 0)),  # overlapping
    ]
    merged = merge_intervals(raw)
    assert merged == [
        Interval(_utc(2026, 5, 4, 9, 0), _utc(2026, 5, 4, 12, 0)),
        Interval(_utc(2026, 5, 4, 14, 0), _utc(2026, 5, 4, 15, 0)),
    ]

    free = subtract_intervals(
        [Interval(_utc(2026, 5, 4, 8, 0), _utc(2026, 5, 4, 17, 0))],
        merged,
    )
    assert free == [
        Interval(_utc(2026, 5, 4, 8, 0), _utc(2026, 5, 4, 9, 0)),
        Interval(_utc(2026, 5, 4, 12, 0), _utc(2026, 5, 4, 14, 0)),
        Interval(_utc(2026, 5, 4, 15, 0), _utc(2026, 5, 4, 17, 0)),
    ]

    other = [Interval(_utc(2026, 5, 4, 11, 0), _utc(2026, 5, 4, 16, 0))]
    common = intersect_interval_sets([free, other])
    assert common == [
        Interval(_utc(2026, 5, 4, 12, 0), _utc(2026, 5, 4, 14, 0)),
        Interval(_utc(2026, 5, 4, 15, 0), _utc(2026, 5, 4, 16, 0)),
    ]


def test_working_hours_cross_timezone_overlap_and_weekend_skip() -> None:
    # 2026-05-02 is Saturday, 2026-05-03 is Sunday, 2026-05-04 is Monday (EDT = UTC-4, BST = UTC+1)
    alice = Participant(
        id="alice",
        name="Alice",
        timezone="America/New_York",
        working_hours=WorkingHours.from_strings("09:00-17:00", "mon-fri"),
    )
    bob = Participant(
        id="bob",
        name="Bob",
        timezone="Europe/London",
        working_hours=WorkingHours.from_strings("09:00-17:00", "mon-fri"),
    )

    # Weekend should produce zero working hours
    weekend = expand_working_hours(alice, _utc(2026, 5, 2, 0, 0), _utc(2026, 5, 4, 0, 0))
    assert weekend == []

    # Monday overlap: NY 09:00-17:00 EDT = 13:00-21:00 UTC; London 09:00-17:00 BST = 08:00-16:00 UTC
    # Common working window is strictly 13:00-16:00 UTC
    slots = find_slots(
        participants=[alice, bob],
        events_by_participant={"alice": [], "bob": []},
        window_start=_utc(2026, 5, 4, 0, 0),
        window_end=_utc(2026, 5, 5, 0, 0),
        duration_min=60,
        step_min=30,
        limit=20,
    )
    assert slots
    for slot in slots:
        assert slot.start >= _utc(2026, 5, 4, 13, 0)
        assert slot.end <= _utc(2026, 5, 4, 16, 0)


def test_find_slots_respects_buffers_and_ranks_breathing_room() -> None:
    alice = Participant(
        id="alice",
        name="Alice",
        timezone="UTC",
        working_hours=WorkingHours.from_strings("09:00-17:00", "mon-fri"),
        buffer_before_min=15,
        buffer_after_min=15,
    )
    busy = [
        Event(
            id="evt_1",
            uid="evt_1@test",
            title="Standup",
            start=_utc(2026, 5, 4, 9, 30),
            end=_utc(2026, 5, 4, 10, 0),
            attendees=("alice",),
        )
    ]

    slots = find_slots(
        participants=[alice],
        events_by_participant={"alice": busy},
        window_start=_utc(2026, 5, 4, 9, 0),
        window_end=_utc(2026, 5, 4, 15, 0),
        duration_min=30,
        step_min=15,
        limit=20,
    )

    # Blocked zone for 09:30-10:00 with 15m buffers is [09:15, 10:15).
    # Therefore 09:00-09:30 and 10:00-10:30 must NOT appear.
    starts = {s.start for s in slots}
    assert _utc(2026, 5, 4, 9, 0) not in starts
    assert _utc(2026, 5, 4, 10, 0) not in starts
    assert _utc(2026, 5, 4, 10, 15) in starts

    # Top-ranked slot should be on the hour with 60+ min breathing room (e.g., 11:00 or 12:00)
    assert slots[0].start.minute == 0
    assert slots[0].start >= _utc(2026, 5, 4, 11, 0)


def test_detect_conflicts_honors_buffers_and_cancelled_events() -> None:
    alice = Participant(id="alice", name="Alice", timezone="UTC", buffer_after_min=10)
    active = Event(
        id="evt_active",
        uid="a@test",
        title="Design Review",
        start=_utc(2026, 5, 4, 10, 0),
        end=_utc(2026, 5, 4, 11, 0),
        attendees=("alice",),
    )
    cancelled = Event(
        id="evt_cancelled",
        uid="c@test",
        title="Cancelled Sync",
        start=_utc(2026, 5, 4, 13, 0),
        end=_utc(2026, 5, 4, 14, 0),
        status="cancelled",
        attendees=("alice",),
    )

    # Proposed 11:05-11:35 violates Alice's 10m post-meeting buffer (ends 11:10)
    conflicts = detect_conflicts(
        _utc(2026, 5, 4, 11, 5),
        _utc(2026, 5, 4, 11, 35),
        [alice],
        {"alice": [active, cancelled]},
    )
    assert len(conflicts) == 1
    assert conflicts[0].event_id == "evt_active"
    assert conflicts[0].overlap_minutes == 5

    # Proposed 13:00-13:30 overlaps only the cancelled event -> zero conflicts
    no_conflicts = detect_conflicts(
        _utc(2026, 5, 4, 13, 0),
        _utc(2026, 5, 4, 13, 30),
        [alice],
        {"alice": [active, cancelled]},
    )
    assert no_conflicts == []

    # Rescheduling evt_active itself excludes self-conflict
    self_excluded = detect_conflicts(
        _utc(2026, 5, 4, 10, 30),
        _utc(2026, 5, 4, 11, 30),
        [alice],
        {"alice": [active]},
        exclude_event_id="evt_active",
    )
    assert self_excluded == []
