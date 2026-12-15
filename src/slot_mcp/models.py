"""Core domain models and validation errors for slot_mcp."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, time, timezone
from typing import Any

from slot_mcp.tz import ensure_utc, format_in_timezone, format_utc, validate_timezone

DAY_NAME_TO_INDEX: dict[str, int] = {
    "mon": 0,
    "monday": 0,
    "tue": 1,
    "tuesday": 1,
    "wed": 2,
    "wednesday": 2,
    "thu": 3,
    "thursday": 3,
    "fri": 4,
    "friday": 4,
    "sat": 5,
    "saturday": 5,
    "sun": 6,
    "sunday": 6,
}
INDEX_TO_DAY_NAME: tuple[str, ...] = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_TIME_RE = re.compile(r"^(\d{1,2}):(\d{2})$")


class SchedulerError(Exception):
    """Base exception for scheduling domain errors."""


class NotFoundError(SchedulerError):
    """Raised when a participant or event cannot be found."""


class ConflictError(SchedulerError):
    """Raised when a booking or reschedule overlaps an existing event."""

    def __init__(self, conflicts: list[Conflict], message: str | None = None) -> None:
        self.conflicts = conflicts
        if message is None:
            titles = ", ".join(f"{c.title!r} ({c.participant_id})" for c in conflicts)
            message = f"Scheduling conflict with {len(conflicts)} event(s): {titles}"
        super().__init__(message)


@dataclass(frozen=True, order=True)
class Interval:
    """Half-open UTC time interval ``[start, end)`` with ``start < end``."""

    start: datetime
    end: datetime

    def __post_init__(self) -> None:
        s = ensure_utc(self.start)
        e = ensure_utc(self.end)
        if s >= e:
            raise ValueError(
                f"Interval start ({s.isoformat()}) must be before end ({e.isoformat()})"
            )
        object.__setattr__(self, "start", s)
        object.__setattr__(self, "end", e)

    @property
    def duration_minutes(self) -> int:
        return int((self.end - self.start).total_seconds() // 60)

    def overlaps(self, other: Interval) -> bool:
        return self.start < other.end and other.start < self.end

    def overlap_minutes(self, other: Interval) -> int:
        if not self.overlaps(other):
            return 0
        lo = max(self.start, other.start)
        hi = min(self.end, other.end)
        return int((hi - lo).total_seconds() // 60)

    def to_dict(self) -> dict[str, Any]:
        return {
            "start": format_utc(self.start),
            "end": format_utc(self.end),
            "duration_minutes": self.duration_minutes,
        }


def parse_hhmm(value: str) -> time:
    """Parse ``HH:MM`` into a ``datetime.time``."""
    match = _TIME_RE.match(value.strip())
    if not match:
        raise ValueError(f"Expected HH:MM time string, got {value!r}")
    hour, minute = int(match.group(1)), int(match.group(2))
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError(f"Time out of range: {value!r}")
    return time(hour=hour, minute=minute)


def parse_weekdays(spec: str | list[int] | list[str] | tuple[int, ...]) -> tuple[int, ...]:
    """Parse weekday specification like ``'mon-fri'``, ``'mon,wed,fri'``, or ``[0, 1, 2]``."""
    if isinstance(spec, (list, tuple)):
        result: set[int] = set()
        for item in spec:
            if isinstance(item, int):
                if not 0 <= item <= 6:
                    raise ValueError(f"Weekday index must be 0..6, got {item}")
                result.add(item)
            else:
                result.update(parse_weekdays(str(item)))
        if not result:
            raise ValueError("At least one working weekday is required")
        return tuple(sorted(result))

    raw = spec.strip().lower()
    if not raw:
        raise ValueError("Weekday specification cannot be empty")
    days: set[int] = set()
    for part in raw.split(","):
        token = part.strip()
        if not token:
            continue
        if "-" in token:
            left, right = token.split("-", 1)
            start_idx = _resolve_day_token(left)
            end_idx = _resolve_day_token(right)
            if start_idx <= end_idx:
                days.update(range(start_idx, end_idx + 1))
            else:
                # Wrap-around range like fri-mon
                days.update(range(start_idx, 7))
                days.update(range(0, end_idx + 1))
        else:
            days.add(_resolve_day_token(token))
    if not days:
        raise ValueError(f"Invalid weekday specification: {spec!r}")
    return tuple(sorted(days))


def _resolve_day_token(token: str) -> int:
    cleaned = token.strip().lower()
    if cleaned.isdigit():
        idx = int(cleaned)
        if 0 <= idx <= 6:
            return idx
        raise ValueError(f"Weekday index out of range: {token!r}")
    if cleaned in DAY_NAME_TO_INDEX:
        return DAY_NAME_TO_INDEX[cleaned]
    raise ValueError(f"Unknown weekday token: {token!r}")


@dataclass(frozen=True)
class WorkingHours:
    """Recurring local working-hour window for a participant."""

    start: time = time(9, 0)
    end: time = time(17, 0)
    weekdays: tuple[int, ...] = (0, 1, 2, 3, 4)

    def __post_init__(self) -> None:
        if self.start >= self.end:
            raise ValueError(
                f"Working hours start ({self.start.strftime('%H:%M')}) must be before "
                f"end ({self.end.strftime('%H:%M')})"
            )
        if not self.weekdays:
            raise ValueError("Working hours must include at least one weekday")
        for d in self.weekdays:
            if not 0 <= d <= 6:
                raise ValueError(f"Weekday out of range: {d}")

    @classmethod
    def from_strings(
        cls,
        hours: str = "09:00-17:00",
        days: str | list[int] | list[str] = "mon-fri",
    ) -> WorkingHours:
        if "-" not in hours:
            raise ValueError(f"Working hours must be formatted 'HH:MM-HH:MM', got {hours!r}")
        left, right = hours.split("-", 1)
        return cls(start=parse_hhmm(left), end=parse_hhmm(right), weekdays=parse_weekdays(days))

    @property
    def start_str(self) -> str:
        return self.start.strftime("%H:%M")

    @property
    def end_str(self) -> str:
        return self.end.strftime("%H:%M")

    @property
    def days_str(self) -> str:
        return ",".join(INDEX_TO_DAY_NAME[d] for d in self.weekdays)

    def to_dict(self) -> dict[str, Any]:
        return {
            "start": self.start_str,
            "end": self.end_str,
            "weekdays": [INDEX_TO_DAY_NAME[d] for d in self.weekdays],
        }


@dataclass(frozen=True)
class Participant:
    """A schedulable calendar participant with timezone, working hours, and buffers."""

    id: str
    name: str
    timezone: str = "UTC"
    email: str = ""
    working_hours: WorkingHours = field(default_factory=WorkingHours)
    buffer_before_min: int = 0
    buffer_after_min: int = 0

    def __post_init__(self) -> None:
        if not self.id.strip():
            raise ValueError("Participant id cannot be empty")
        if not self.name.strip():
            raise ValueError("Participant name cannot be empty")
        normalized_tz = validate_timezone(self.timezone)
        object.__setattr__(self, "timezone", normalized_tz)
        if self.buffer_before_min < 0 or self.buffer_after_min < 0:
            raise ValueError("Buffer minutes must be non-negative")

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "email": self.email,
            "timezone": self.timezone,
            "working_hours": self.working_hours.to_dict(),
            "buffer_before_min": self.buffer_before_min,
            "buffer_after_min": self.buffer_after_min,
        }


@dataclass(frozen=True)
class Event:
    """A scheduled calendar event stored in UTC with participant links and buffers."""

    id: str
    uid: str
    title: str
    start: datetime
    end: datetime
    timezone: str = "UTC"
    status: str = "confirmed"
    attendees: tuple[str, ...] = ()
    description: str = ""
    location: str = ""
    buffer_before_min: int = 0
    buffer_after_min: int = 0
    source: str = "manual"
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    updated_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    def __post_init__(self) -> None:
        s = ensure_utc(self.start)
        e = ensure_utc(self.end)
        if s >= e:
            raise ValueError("Event start must be strictly before end")
        if self.status not in {"confirmed", "tentative", "cancelled"}:
            raise ValueError(f"Unsupported event status: {self.status!r}")
        if self.buffer_before_min < 0 or self.buffer_after_min < 0:
            raise ValueError("Event buffer minutes must be non-negative")
        object.__setattr__(self, "start", s)
        object.__setattr__(self, "end", e)
        object.__setattr__(self, "created_at", ensure_utc(self.created_at))
        object.__setattr__(self, "updated_at", ensure_utc(self.updated_at))

    @property
    def interval(self) -> Interval:
        return Interval(self.start, self.end)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "uid": self.uid,
            "title": self.title,
            "start_utc": format_utc(self.start),
            "end_utc": format_utc(self.end),
            "start_local": format_in_timezone(self.start, self.timezone),
            "end_local": format_in_timezone(self.end, self.timezone),
            "timezone": self.timezone,
            "status": self.status,
            "attendees": list(self.attendees),
            "description": self.description,
            "location": self.location,
            "buffer_before_min": self.buffer_before_min,
            "buffer_after_min": self.buffer_after_min,
            "source": self.source,
            "created_at": format_utc(self.created_at),
            "updated_at": format_utc(self.updated_at),
        }


@dataclass(frozen=True)
class Conflict:
    """Details of an overlap between a proposed meeting and an existing event."""

    event_id: str
    title: str
    participant_id: str
    event_start: datetime
    event_end: datetime
    buffered_start: datetime
    buffered_end: datetime
    overlap_minutes: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_id": self.event_id,
            "title": self.title,
            "participant_id": self.participant_id,
            "event_start_utc": format_utc(self.event_start),
            "event_end_utc": format_utc(self.event_end),
            "buffered_start_utc": format_utc(self.buffered_start),
            "buffered_end_utc": format_utc(self.buffered_end),
            "overlap_minutes": self.overlap_minutes,
        }


@dataclass(frozen=True)
class CandidateSlot:
    """A ranked available meeting slot returned by the interval solver."""

    start: datetime
    end: datetime
    score: float
    reasons: tuple[str, ...]
    local_times: dict[str, str]

    def to_dict(self) -> dict[str, Any]:
        return {
            "start_utc": format_utc(self.start),
            "end_utc": format_utc(self.end),
            "duration_minutes": int((self.end - self.start).total_seconds() // 60),
            "score": round(self.score, 2),
            "reasons": list(self.reasons),
            "local_times": dict(self.local_times),
        }
