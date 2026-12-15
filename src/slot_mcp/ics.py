"""RFC 5545 iCalendar (.ics) parser and exporter.

Supports:
- Line unfolding (CRLF/LF followed by space or tab) and 75-octet folding on export
- RFC 5545 TEXT escaping and unescaping
- DTSTART / DTEND in UTC (``Z``), ``TZID=...``, floating local time, and ``VALUE=DATE``
- ``DURATION`` (ISO-8601 duration such as ``PT45M``, ``PT1H30M``, ``P1D``)
- ``STATUS``, ``TRANSP`` (transparent events skipped for busy blocks when requested)
- ``ATTENDEE`` extraction (``mailto:...``)
- Recurring ``RRULE`` expansion for ``DAILY`` and ``WEEKLY`` frequencies (``INTERVAL``,
  ``COUNT``, ``UNTIL``, ``BYDAY``) bounded to an evaluation window.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from slot_mcp.models import Event
from slot_mcp.tz import ensure_utc, resolve_timezone

_DURATION_RE = re.compile(
    r"^(?P<sign>[+-])?P(?:(?P<weeks>\d+)W|(?P<days>\d+)D)?"
    r"(?:T(?:(?P<hours>\d+)H)?(?:(?P<minutes>\d+)M)?(?:(?P<seconds>\d+)S)?)?$"
)
_ICS_BYDAY = {
    "MO": 0,
    "TU": 1,
    "WE": 2,
    "TH": 3,
    "FR": 4,
    "SA": 5,
    "SU": 6,
}


class ICSParseError(ValueError):
    """Raised when an iCalendar payload is malformed."""


@dataclass(frozen=True)
class ParsedICSEvent:
    """Intermediate representation of a parsed RFC 5545 ``VEVENT``."""

    uid: str
    title: str
    start: datetime
    end: datetime
    timezone: str
    status: str = "confirmed"
    transparent: bool = False
    description: str = ""
    location: str = ""
    attendees: tuple[str, ...] = ()


def unfold_ics_lines(text: str) -> list[str]:
    """Unfold RFC 5545 folded lines (CRLF/LF + single space or horizontal tab)."""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    raw_lines = normalized.split("\n")
    unfolded: list[str] = []
    for line in raw_lines:
        if line.startswith((" ", "\t")) and unfolded:
            unfolded[-1] += line[1:]
        else:
            unfolded.append(line)
    return [line for line in unfolded if line != ""]


def fold_ics_line(line: str, limit: int = 75) -> str:
    """Fold a content line to <= 75 UTF-8 octets with CRLF + single space continuations."""
    encoded = line.encode("utf-8")
    if len(encoded) <= limit:
        return line

    chunks: list[str] = []
    current = ""
    current_bytes = 0
    max_bytes = limit
    for ch in line:
        ch_bytes = len(ch.encode("utf-8"))
        if current_bytes + ch_bytes > max_bytes and current:
            chunks.append(current)
            current = ch
            current_bytes = ch_bytes
            max_bytes = limit - 1  # account for leading space on continuation lines
        else:
            current += ch
            current_bytes += ch_bytes
    if current:
        chunks.append(current)
    return "\r\n ".join(chunks)


def escape_ics_text(value: str) -> str:
    """Escape characters per RFC 5545 Section 3.3.11."""
    return (
        value.replace("\\", "\\\\")
        .replace("\r\n", "\\n")
        .replace("\n", "\\n")
        .replace(";", "\\;")
        .replace(",", "\\,")
    )


def unescape_ics_text(value: str) -> str:
    """Unescape RFC 5545 TEXT values."""
    out: list[str] = []
    i = 0
    n = len(value)
    while i < n:
        ch = value[i]
        if ch == "\\" and i + 1 < n:
            nxt = value[i + 1]
            if nxt in ("n", "N"):
                out.append("\n")
            elif nxt in ("\\", ",", ";"):
                out.append(nxt)
            else:
                out.append(nxt)
            i += 2
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def _split_property_line(line: str) -> tuple[str, dict[str, str], str]:
    """Split ``NAME;PARAM=VAL:VALUE`` respecting quoted parameter values."""
    in_quotes = False
    colon_idx = -1
    for idx, ch in enumerate(line):
        if ch == '"':
            in_quotes = not in_quotes
        elif ch == ":" and not in_quotes:
            colon_idx = idx
            break
    if colon_idx < 0:
        raise ICSParseError(f"Malformed iCalendar property line (missing ':'): {line!r}")

    header = line[:colon_idx]
    value = line[colon_idx + 1 :]

    parts: list[str] = []
    buf: list[str] = []
    in_quotes = False
    for ch in header:
        if ch == '"':
            in_quotes = not in_quotes
            buf.append(ch)
        elif ch == ";" and not in_quotes:
            parts.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
    parts.append("".join(buf))

    name = parts[0].strip().upper()
    params: dict[str, str] = {}
    for raw_param in parts[1:]:
        if "=" in raw_param:
            k, v = raw_param.split("=", 1)
            params[k.strip().upper()] = v.strip().strip('"')
    return name, params, value


def parse_ics_duration(value: str) -> timedelta:
    """Parse an RFC 5545 DURATION string (e.g. ``PT1H30M``, ``P1D``, ``PT45M``)."""
    match = _DURATION_RE.match(value.strip())
    if not match or value.strip() in {"P", "PT", "+P", "-P"}:
        raise ICSParseError(f"Invalid RFC 5545 DURATION: {value!r}")
    sign = -1 if match.group("sign") == "-" else 1
    weeks = int(match.group("weeks") or 0)
    days = int(match.group("days") or 0)
    hours = int(match.group("hours") or 0)
    minutes = int(match.group("minutes") or 0)
    seconds = int(match.group("seconds") or 0)
    delta = timedelta(weeks=weeks, days=days, hours=hours, minutes=minutes, seconds=seconds)
    return delta * sign


def parse_ics_datetime(
    value: str,
    params: dict[str, str],
    default_timezone: str = "UTC",
) -> tuple[datetime, str, bool]:
    """Parse an RFC 5545 DATE or DATE-TIME value.

    Returns ``(utc_datetime, tz_name, is_all_day)``.
    """
    raw = value.strip()
    is_date_only = params.get("VALUE", "").upper() == "DATE" or (len(raw) == 8 and raw.isdigit())
    tz_name = params.get("TZID") or default_timezone

    if is_date_only:
        try:
            dt_naive = datetime.strptime(raw, "%Y%m%d")
        except ValueError as exc:
            raise ICSParseError(f"Invalid RFC 5545 DATE value: {value!r}") from exc
        tz = resolve_timezone(tz_name)
        return dt_naive.replace(tzinfo=tz).astimezone(timezone.utc), tz_name, True

    if raw.endswith("Z"):
        try:
            dt = datetime.strptime(raw, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
        except ValueError as exc:
            raise ICSParseError(f"Invalid UTC DATE-TIME value: {value!r}") from exc
        return dt, "UTC", False

    try:
        dt_naive = datetime.strptime(raw, "%Y%m%dT%H%M%S")
    except ValueError as exc:
        raise ICSParseError(f"Invalid DATE-TIME value: {value!r}") from exc
    tz = resolve_timezone(tz_name)
    return dt_naive.replace(tzinfo=tz).astimezone(timezone.utc), tz_name, False


def _expand_rrule(
    start_utc: datetime,
    duration: timedelta,
    tz_name: str,
    rrule_str: str,
    window_start: datetime | None,
    window_end: datetime | None,
    max_occurrences: int = 200,
) -> list[tuple[datetime, datetime]]:
    """Expand DAILY/WEEKLY RFC 5545 RRULE instances preserving local wall time across DST."""
    parts: dict[str, str] = {}
    for item in rrule_str.split(";"):
        if "=" in item:
            k, v = item.split("=", 1)
            parts[k.strip().upper()] = v.strip().upper()

    freq = parts.get("FREQ")
    if freq not in {"DAILY", "WEEKLY"}:
        return [(start_utc, start_utc + duration)]

    interval = max(1, int(parts.get("INTERVAL", "1")))
    count = int(parts["COUNT"]) if "COUNT" in parts else None
    until_utc: datetime | None = None
    if "UNTIL" in parts:
        until_utc, _, _ = parse_ics_datetime(parts["UNTIL"], {}, tz_name)

    horizon_end = window_end or (start_utc + timedelta(days=90))
    if until_utc is not None and until_utc < horizon_end:
        horizon_end = until_utc

    tz = resolve_timezone(tz_name)
    local_start = start_utc.astimezone(tz)
    wall_time = local_start.timetz().replace(tzinfo=None)
    start_date = local_start.date()

    byday: list[int] | None = None
    if "BYDAY" in parts:
        parsed_days = [
            _ICS_BYDAY[d[-2:]] for d in parts["BYDAY"].split(",") if d[-2:] in _ICS_BYDAY
        ]
        if parsed_days:
            byday = sorted(set(parsed_days))

    results: list[tuple[datetime, datetime]] = []
    emitted = 0

    if freq == "DAILY":
        cursor_date = start_date
        while emitted < max_occurrences:
            inst_local = datetime.combine(cursor_date, wall_time).replace(tzinfo=tz)
            inst_start = inst_local.astimezone(timezone.utc)
            if inst_start > horizon_end:
                break
            if until_utc is not None and inst_start > until_utc:
                break
            inst_end = inst_start + duration
            emitted += 1
            if window_start is None or inst_end > window_start:
                results.append((inst_start, inst_end))
            if count is not None and emitted >= count:
                break
            cursor_date += timedelta(days=interval)
    else:
        # WEEKLY
        target_days = byday if byday is not None else [start_date.weekday()]
        week_monday = start_date - timedelta(days=start_date.weekday())
        while emitted < max_occurrences:
            stop = False
            for wd in target_days:
                cand_date = week_monday + timedelta(days=wd)
                if cand_date < start_date:
                    continue
                inst_local = datetime.combine(cand_date, wall_time).replace(tzinfo=tz)
                inst_start = inst_local.astimezone(timezone.utc)
                if inst_start > horizon_end or (until_utc is not None and inst_start > until_utc):
                    stop = True
                    break
                inst_end = inst_start + duration
                emitted += 1
                if window_start is None or inst_end > window_start:
                    results.append((inst_start, inst_end))
                if count is not None and emitted >= count:
                    stop = True
                    break
                if emitted >= max_occurrences:
                    stop = True
                    break
            if stop:
                break
            week_monday += timedelta(weeks=interval)

    return results or [(start_utc, start_utc + duration)]


def parse_ics(
    ics_text: str,
    default_timezone: str = "UTC",
    window_start: datetime | None = None,
    window_end: datetime | None = None,
) -> list[ParsedICSEvent]:
    """Parse an RFC 5545 ``VCALENDAR`` document into ``ParsedICSEvent`` objects."""
    if not ics_text or not ics_text.strip():
        raise ICSParseError("Empty iCalendar content")

    lines = unfold_ics_lines(ics_text)
    if not any(line.upper() == "BEGIN:VCALENDAR" for line in lines):
        raise ICSParseError("Missing BEGIN:VCALENDAR header")

    events: list[ParsedICSEvent] = []
    in_event = False
    props: list[tuple[str, dict[str, str], str]] = []
    event_index = 0

    for line in lines:
        upper = line.upper()
        if upper == "BEGIN:VEVENT":
            if in_event:
                raise ICSParseError("Nested BEGIN:VEVENT is not allowed")
            in_event = True
            props = []
            continue
        if upper == "END:VEVENT":
            if not in_event:
                raise ICSParseError("Encountered END:VEVENT without matching BEGIN:VEVENT")
            in_event = False
            event_index += 1
            events.extend(
                _build_events_from_props(
                    props,
                    event_index=event_index,
                    default_timezone=default_timezone,
                    window_start=window_start,
                    window_end=window_end,
                )
            )
            props = []
            continue
        if in_event:
            props.append(_split_property_line(line))

    if in_event:
        raise ICSParseError("Unterminated VEVENT block (missing END:VEVENT)")

    return events


def _build_events_from_props(
    props: list[tuple[str, dict[str, str], str]],
    event_index: int,
    default_timezone: str,
    window_start: datetime | None,
    window_end: datetime | None,
) -> list[ParsedICSEvent]:
    uid = ""
    summary = "Untitled Event"
    description = ""
    location = ""
    status = "confirmed"
    transparent = False
    dtstart_raw: tuple[dict[str, str], str] | None = None
    dtend_raw: tuple[dict[str, str], str] | None = None
    duration_raw: str | None = None
    rrule_raw: str | None = None
    attendees: list[str] = []

    for name, params, value in props:
        if name == "UID":
            uid = value.strip()
        elif name == "SUMMARY":
            summary = unescape_ics_text(value.strip()) or "Untitled Event"
        elif name == "DESCRIPTION":
            description = unescape_ics_text(value)
        elif name == "LOCATION":
            location = unescape_ics_text(value)
        elif name == "STATUS":
            low = value.strip().lower()
            if low in {"confirmed", "tentative", "cancelled"}:
                status = low
        elif name == "TRANSP":
            transparent = value.strip().upper() == "TRANSPARENT"
        elif name == "DTSTART":
            dtstart_raw = (params, value)
        elif name == "DTEND":
            dtend_raw = (params, value)
        elif name == "DURATION":
            duration_raw = value.strip()
        elif name == "RRULE":
            rrule_raw = value.strip()
        elif name == "ATTENDEE":
            cleaned = value.strip()
            if cleaned.lower().startswith("mailto:"):
                cleaned = cleaned[7:]
            if cleaned:
                attendees.append(cleaned)

    if dtstart_raw is None:
        raise ICSParseError(f"VEVENT #{event_index} missing required DTSTART property")

    start_utc, tz_name, is_all_day = parse_ics_datetime(
        dtstart_raw[1], dtstart_raw[0], default_timezone=default_timezone
    )

    if dtend_raw is not None:
        end_utc, _, _ = parse_ics_datetime(dtend_raw[1], dtend_raw[0], default_timezone=tz_name)
    elif duration_raw is not None:
        end_utc = start_utc + parse_ics_duration(duration_raw)
    elif is_all_day:
        end_utc = start_utc + timedelta(days=1)
    else:
        raise ICSParseError(f"VEVENT #{event_index} missing both DTEND and DURATION")

    if end_utc <= start_utc:
        raise ICSParseError(f"VEVENT #{event_index} has DTEND <= DTSTART")

    base_uid = uid or f"imported-{event_index}-{int(start_utc.timestamp())}@slot-mcp"
    duration = end_utc - start_utc

    if rrule_raw:
        instances = _expand_rrule(
            start_utc=start_utc,
            duration=duration,
            tz_name=tz_name,
            rrule_str=rrule_raw,
            window_start=window_start,
            window_end=window_end,
        )
        out: list[ParsedICSEvent] = []
        for idx, (inst_start, inst_end) in enumerate(instances):
            inst_uid = base_uid if idx == 0 else f"{base_uid}#r{idx}"
            out.append(
                ParsedICSEvent(
                    uid=inst_uid,
                    title=summary,
                    start=inst_start,
                    end=inst_end,
                    timezone=tz_name,
                    status=status,
                    transparent=transparent,
                    description=description,
                    location=location,
                    attendees=tuple(attendees),
                )
            )
        return out

    return [
        ParsedICSEvent(
            uid=base_uid,
            title=summary,
            start=start_utc,
            end=end_utc,
            timezone=tz_name,
            status=status,
            transparent=transparent,
            description=description,
            location=location,
            attendees=tuple(attendees),
        )
    ]


def export_ics(
    events: Iterable[Event],
    prodid: str = "-//slot-mcp//appointment-scheduler-mcp//EN",
) -> str:
    """Serialize an iterable of ``Event`` instances into an RFC 5545 ``VCALENDAR`` string."""
    now_stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    lines: list[str] = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        f"PRODID:{prodid}",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
    ]

    for ev in events:
        start_str = ensure_utc(ev.start).strftime("%Y%m%dT%H%M%SZ")
        end_str = ensure_utc(ev.end).strftime("%Y%m%dT%H%M%SZ")
        lines.append("BEGIN:VEVENT")
        lines.append(f"UID:{ev.uid}")
        lines.append(f"DTSTAMP:{now_stamp}")
        lines.append(f"DTSTART:{start_str}")
        lines.append(f"DTEND:{end_str}")
        lines.append(f"SUMMARY:{escape_ics_text(ev.title)}")
        lines.append(f"STATUS:{ev.status.upper()}")
        if ev.description:
            lines.append(f"DESCRIPTION:{escape_ics_text(ev.description)}")
        if ev.location:
            lines.append(f"LOCATION:{escape_ics_text(ev.location)}")
        for attendee in ev.attendees:
            if "@" in attendee:
                lines.append(f"ATTENDEE:mailto:{attendee}")
            else:
                lines.append(f"ATTENDEE;CN={escape_ics_text(attendee)}:mailto:{attendee}@local")
        lines.append("END:VEVENT")

    lines.append("END:VCALENDAR")
    folded = [fold_ics_line(line) for line in lines]
    return "\r\n".join(folded) + "\r\n"
