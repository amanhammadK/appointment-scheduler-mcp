"""Timezone resolution and ISO-8601 datetime helpers.

Uses Python's standard library ``zoneinfo.ZoneInfo`` as the primary backend.
On environments without system IANA tzdata (such as bare Windows without the
optional ``tzdata`` package), falls back to a built-in pure-stdlib DST rule
table covering common IANA zones and fixed UTC offsets.
"""

from __future__ import annotations

import calendar
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone, tzinfo
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


class UnknownTimezoneError(ValueError):
    """Raised when an IANA timezone or fixed offset cannot be resolved."""


_FIXED_OFFSET_RE = re.compile(
    r"^(?:UTC|GMT)?\s*([+-])(\d{2})(?::?(\d{2}))?$",
    re.IGNORECASE,
)
_ETC_GMT_RE = re.compile(r"^Etc/GMT([+-])(\d{1,2})$")


@dataclass(frozen=True)
class _DstTransitionRule:
    """Describes an annual DST transition rule in local wall time."""

    month: int
    weekday: int  # 0=Mon .. 6=Sun
    occurrence: int  # 1..4 for nth weekday, -1 for last weekday
    hour: int
    minute: int = 0
    is_utc: bool = False  # True for EU rules defined at 01:00 UTC

    def transition_utc(self, year: int, offset_before_min: int) -> datetime:
        day = _nth_weekday_of_month(year, self.month, self.weekday, self.occurrence)
        if self.is_utc:
            return datetime(year, self.month, day, self.hour, self.minute, tzinfo=timezone.utc)
        local_naive = datetime(year, self.month, day, self.hour, self.minute)
        return (local_naive - timedelta(minutes=offset_before_min)).replace(tzinfo=timezone.utc)


def _nth_weekday_of_month(year: int, month: int, weekday: int, occurrence: int) -> int:
    first_wd, days_in_month = calendar.monthrange(year, month)
    if occurrence > 0:
        delta = (weekday - first_wd) % 7
        return 1 + delta + 7 * (occurrence - 1)
    last_wd = (first_wd + days_in_month - 1) % 7
    delta = (last_wd - weekday) % 7
    return days_in_month - delta


class RuleTimezone(tzinfo):
    """Pure-stdlib DST-aware ``tzinfo`` used only when system tzdata is absent."""

    def __init__(
        self,
        key: str,
        std_offset_min: int,
        std_abbr: str,
        dst_offset_min: int | None = None,
        dst_abbr: str | None = None,
        dst_start: _DstTransitionRule | None = None,
        dst_end: _DstTransitionRule | None = None,
    ) -> None:
        self.key = key
        self._std_offset = timedelta(minutes=std_offset_min)
        self._std_offset_min = std_offset_min
        self._std_abbr = std_abbr
        self._dst_offset = (
            timedelta(minutes=dst_offset_min) if dst_offset_min is not None else self._std_offset
        )
        self._dst_offset_min = dst_offset_min if dst_offset_min is not None else std_offset_min
        self._dst_abbr = dst_abbr or std_abbr
        self._dst_start = dst_start
        self._dst_end = dst_end
        self._dst_delta = self._dst_offset - self._std_offset

    def _is_dst_utc(self, dt_utc: datetime) -> bool:
        if self._dst_start is None or self._dst_end is None or self._dst_delta == timedelta(0):
            return False
        year = dt_utc.year
        start_utc = self._dst_start.transition_utc(year, self._std_offset_min)
        end_utc = self._dst_end.transition_utc(year, self._dst_offset_min)
        if start_utc < end_utc:
            # Northern hemisphere
            return start_utc <= dt_utc < end_utc
        # Southern hemisphere (DST spans New Year)
        return dt_utc >= start_utc or dt_utc < end_utc

    def _is_dst_local(self, dt: datetime) -> bool:
        if self._dst_start is None or self._dst_end is None or self._dst_delta == timedelta(0):
            return False
        # Convert wall time using both candidate offsets and check consistency.
        naive = dt.replace(tzinfo=None)
        cand_dst_utc = (naive - self._dst_offset).replace(tzinfo=timezone.utc)
        cand_std_utc = (naive - self._std_offset).replace(tzinfo=timezone.utc)
        valid_dst = self._is_dst_utc(cand_dst_utc)
        valid_std = not self._is_dst_utc(cand_std_utc)
        if valid_dst and valid_std:
            # Ambiguous fall-back hour: fold=0 is first occurrence (DST), fold=1 is second (STD)
            return dt.fold == 0
        if valid_dst:
            return True
        if valid_std:
            return False
        # Non-existent spring-forward gap: advance past the gap using standard offset.
        return dt.fold == 1

    def utcoffset(self, dt: datetime | None) -> timedelta:
        if dt is None:
            return self._std_offset
        return self._dst_offset if self._is_dst_local(dt) else self._std_offset

    def dst(self, dt: datetime | None) -> timedelta:
        if dt is None:
            return timedelta(0)
        return self._dst_delta if self._is_dst_local(dt) else timedelta(0)

    def tzname(self, dt: datetime | None) -> str:
        if dt is None:
            return self._std_abbr
        return self._dst_abbr if self._is_dst_local(dt) else self._std_abbr

    def fromutc(self, dt: datetime) -> datetime:
        if dt.tzinfo is not self:
            raise ValueError("fromutc: dt.tzinfo is not self")
        dt_utc = dt.replace(tzinfo=timezone.utc)
        in_dst = self._is_dst_utc(dt_utc)
        offset = self._dst_offset if in_dst else self._std_offset
        local = dt + offset
        # Detect second occurrence of an ambiguous hour so fold=1 is set accurately.
        if not in_dst and self._dst_delta > timedelta(0):
            earlier_utc = dt_utc - self._dst_delta
            if self._is_dst_utc(earlier_utc):
                local = local.replace(fold=1)
        return local

    def __repr__(self) -> str:
        return f"RuleTimezone({self.key!r})"

    def __str__(self) -> str:
        return self.key


# Standard annual DST transition rules
_US_START = _DstTransitionRule(month=3, weekday=6, occurrence=2, hour=2)
_US_END = _DstTransitionRule(month=11, weekday=6, occurrence=1, hour=2)

_EU_START = _DstTransitionRule(month=3, weekday=6, occurrence=-1, hour=1, is_utc=True)
_EU_END = _DstTransitionRule(month=10, weekday=6, occurrence=-1, hour=1, is_utc=True)

_AU_START = _DstTransitionRule(month=10, weekday=6, occurrence=1, hour=2)
_AU_END = _DstTransitionRule(month=4, weekday=6, occurrence=1, hour=3)

_NZ_START = _DstTransitionRule(month=9, weekday=6, occurrence=-1, hour=2)
_NZ_END = _DstTransitionRule(month=4, weekday=6, occurrence=1, hour=3)


def _build_fallback_zones() -> dict[str, RuleTimezone]:
    zones: list[RuleTimezone] = [
        # UTC
        RuleTimezone("UTC", 0, "UTC"),
        RuleTimezone("Etc/UTC", 0, "UTC"),
        RuleTimezone("GMT", 0, "GMT"),
        # North America (US & Canada)
        RuleTimezone("America/New_York", -300, "EST", -240, "EDT", _US_START, _US_END),
        RuleTimezone("America/Toronto", -300, "EST", -240, "EDT", _US_START, _US_END),
        RuleTimezone("America/Detroit", -300, "EST", -240, "EDT", _US_START, _US_END),
        RuleTimezone("America/Chicago", -360, "CST", -300, "CDT", _US_START, _US_END),
        RuleTimezone("America/Winnipeg", -360, "CST", -300, "CDT", _US_START, _US_END),
        RuleTimezone("America/Denver", -420, "MST", -360, "MDT", _US_START, _US_END),
        RuleTimezone("America/Edmonton", -420, "MST", -360, "MDT", _US_START, _US_END),
        RuleTimezone("America/Phoenix", -420, "MST"),
        RuleTimezone("America/Los_Angeles", -480, "PST", -420, "PDT", _US_START, _US_END),
        RuleTimezone("America/Vancouver", -480, "PST", -420, "PDT", _US_START, _US_END),
        RuleTimezone("America/Anchorage", -540, "AKST", -480, "AKDT", _US_START, _US_END),
        RuleTimezone("Pacific/Honolulu", -600, "HST"),
        RuleTimezone("America/Halifax", -240, "AST", -180, "ADT", _US_START, _US_END),
        RuleTimezone("America/St_Johns", -210, "NST", -150, "NDT", _US_START, _US_END),
        # Latin America
        RuleTimezone("America/Mexico_City", -360, "CST"),
        RuleTimezone("America/Bogota", -300, "COT"),
        RuleTimezone("America/Lima", -300, "PET"),
        RuleTimezone("America/Sao_Paulo", -180, "BRT"),
        RuleTimezone("America/Argentina/Buenos_Aires", -180, "ART"),
        # Europe
        RuleTimezone("Europe/London", 0, "GMT", 60, "BST", _EU_START, _EU_END),
        RuleTimezone("Europe/Dublin", 0, "GMT", 60, "IST", _EU_START, _EU_END),
        RuleTimezone("Europe/Lisbon", 0, "WET", 60, "WEST", _EU_START, _EU_END),
        RuleTimezone("Europe/Paris", 60, "CET", 120, "CEST", _EU_START, _EU_END),
        RuleTimezone("Europe/Berlin", 60, "CET", 120, "CEST", _EU_START, _EU_END),
        RuleTimezone("Europe/Madrid", 60, "CET", 120, "CEST", _EU_START, _EU_END),
        RuleTimezone("Europe/Rome", 60, "CET", 120, "CEST", _EU_START, _EU_END),
        RuleTimezone("Europe/Amsterdam", 60, "CET", 120, "CEST", _EU_START, _EU_END),
        RuleTimezone("Europe/Brussels", 60, "CET", 120, "CEST", _EU_START, _EU_END),
        RuleTimezone("Europe/Zurich", 60, "CET", 120, "CEST", _EU_START, _EU_END),
        RuleTimezone("Europe/Vienna", 60, "CET", 120, "CEST", _EU_START, _EU_END),
        RuleTimezone("Europe/Stockholm", 60, "CET", 120, "CEST", _EU_START, _EU_END),
        RuleTimezone("Europe/Oslo", 60, "CET", 120, "CEST", _EU_START, _EU_END),
        RuleTimezone("Europe/Copenhagen", 60, "CET", 120, "CEST", _EU_START, _EU_END),
        RuleTimezone("Europe/Warsaw", 60, "CET", 120, "CEST", _EU_START, _EU_END),
        RuleTimezone("Europe/Prague", 60, "CET", 120, "CEST", _EU_START, _EU_END),
        RuleTimezone("Europe/Athens", 120, "EET", 180, "EEST", _EU_START, _EU_END),
        RuleTimezone("Europe/Helsinki", 120, "EET", 180, "EEST", _EU_START, _EU_END),
        RuleTimezone("Europe/Bucharest", 120, "EET", 180, "EEST", _EU_START, _EU_END),
        RuleTimezone("Europe/Kyiv", 120, "EET", 180, "EEST", _EU_START, _EU_END),
        RuleTimezone("Europe/Istanbul", 180, "TRT"),
        RuleTimezone("Europe/Moscow", 180, "MSK"),
        # Middle East & Africa
        RuleTimezone("Africa/Lagos", 60, "WAT"),
        RuleTimezone("Africa/Johannesburg", 120, "SAST"),
        RuleTimezone("Africa/Cairo", 120, "EET"),
        RuleTimezone("Africa/Nairobi", 180, "EAT"),
        RuleTimezone("Asia/Riyadh", 180, "AST"),
        RuleTimezone("Asia/Dubai", 240, "GST"),
        # Asia
        RuleTimezone("Asia/Karachi", 300, "PKT"),
        RuleTimezone("Asia/Kolkata", 330, "IST"),
        RuleTimezone("Asia/Calcutta", 330, "IST"),
        RuleTimezone("Asia/Kathmandu", 345, "NPT"),
        RuleTimezone("Asia/Dhaka", 360, "BST"),
        RuleTimezone("Asia/Bangkok", 420, "ICT"),
        RuleTimezone("Asia/Jakarta", 420, "WIB"),
        RuleTimezone("Asia/Singapore", 480, "SGT"),
        RuleTimezone("Asia/Hong_Kong", 480, "HKT"),
        RuleTimezone("Asia/Shanghai", 480, "CST"),
        RuleTimezone("Asia/Taipei", 480, "CST"),
        RuleTimezone("Asia/Manila", 480, "PST"),
        RuleTimezone("Asia/Tokyo", 540, "JST"),
        RuleTimezone("Asia/Seoul", 540, "KST"),
        # Oceania
        RuleTimezone("Australia/Perth", 480, "AWST"),
        RuleTimezone("Australia/Brisbane", 600, "AEST"),
        RuleTimezone("Australia/Sydney", 600, "AEST", 660, "AEDT", _AU_START, _AU_END),
        RuleTimezone("Australia/Melbourne", 600, "AEST", 660, "AEDT", _AU_START, _AU_END),
        RuleTimezone("Australia/Adelaide", 570, "ACST", 630, "ACDT", _AU_START, _AU_END),
        RuleTimezone("Pacific/Auckland", 720, "NZST", 780, "NZDT", _NZ_START, _NZ_END),
    ]
    return {z.key: z for z in zones}


FALLBACK_ZONES: dict[str, RuleTimezone] = _build_fallback_zones()

# Common legacy aliases mapped to canonical IANA names
_ALIASES: dict[str, str] = {
    "Z": "UTC",
    "US/Eastern": "America/New_York",
    "US/Central": "America/Chicago",
    "US/Mountain": "America/Denver",
    "US/Pacific": "America/Los_Angeles",
    "Asia/Calcutta": "Asia/Kolkata",
    "Europe/Kiev": "Europe/Kyiv",
}


def resolve_timezone(tz_name: str) -> tzinfo:
    """Resolve an IANA timezone name or fixed UTC offset to a ``tzinfo`` object."""
    cleaned = tz_name.strip()
    if not cleaned:
        raise UnknownTimezoneError("Timezone name cannot be empty")

    canonical = _ALIASES.get(cleaned, cleaned)
    if canonical.upper() in {"UTC", "Z", "ETC/UTC"}:
        return timezone.utc

    # Check fixed offsets like +05:00, -0400, UTC+02:00
    fixed_match = _FIXED_OFFSET_RE.match(canonical)
    if fixed_match:
        sign = 1 if fixed_match.group(1) == "+" else -1
        hours = int(fixed_match.group(2))
        minutes = int(fixed_match.group(3) or "0")
        if hours > 23 or minutes > 59:
            raise UnknownTimezoneError(f"Invalid UTC offset: {tz_name!r}")
        return timezone(timedelta(minutes=sign * (hours * 60 + minutes)))

    # POSIX Etc/GMT sign convention is inverted (Etc/GMT+5 == UTC-5)
    etc_match = _ETC_GMT_RE.match(canonical)
    if etc_match:
        sign = -1 if etc_match.group(1) == "+" else 1
        hours = int(etc_match.group(2))
        if hours > 14:
            raise UnknownTimezoneError(f"Invalid Etc/GMT offset: {tz_name!r}")
        return timezone(timedelta(hours=sign * hours))

    # Primary backend: standard library zoneinfo
    try:
        return ZoneInfo(canonical)
    except (ZoneInfoNotFoundError, KeyError, ValueError):
        pass

    # Fallback: built-in DST rule table (for platforms without system tzdata)
    if canonical in FALLBACK_ZONES:
        return FALLBACK_ZONES[canonical]

    raise UnknownTimezoneError(
        f"Unknown timezone {tz_name!r}. Use an IANA identifier such as 'America/New_York' "
        "or install the optional 'tzdata' package for full platform coverage."
    )


def validate_timezone(tz_name: str) -> str:
    """Validate and return the normalized timezone string."""
    cleaned = tz_name.strip()
    resolve_timezone(cleaned)
    return _ALIASES.get(cleaned, cleaned)


def parse_iso_datetime(value: str, default_tz: str = "UTC") -> datetime:
    """Parse an ISO-8601 datetime string and return a UTC-aware ``datetime``.

    Naive strings (no offset / ``Z`` suffix) are interpreted in ``default_tz``.
    Date-only strings (``YYYY-MM-DD``) are interpreted as ``00:00:00`` in ``default_tz``.
    """
    raw = value.strip()
    if not raw:
        raise ValueError("Datetime string cannot be empty")
    if raw.endswith(("Z", "z")):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError as exc:
        raise ValueError(f"Invalid ISO-8601 datetime: {value!r}") from exc

    if dt.tzinfo is None:
        tz = resolve_timezone(default_tz)
        dt = dt.replace(tzinfo=tz)
    return dt.astimezone(timezone.utc)


def ensure_utc(dt: datetime, default_tz: str = "UTC") -> datetime:
    """Convert ``dt`` to a UTC-aware ``datetime``."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=resolve_timezone(default_tz)).astimezone(timezone.utc)
    return dt.astimezone(timezone.utc)


def format_utc(dt: datetime) -> str:
    """Format a UTC datetime as canonical RFC 3339 ``YYYY-MM-DDTHH:MM:SSZ``."""
    utc_dt = ensure_utc(dt).replace(microsecond=0)
    return utc_dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def format_in_timezone(dt: datetime, tz_name: str) -> str:
    """Format a datetime in ``tz_name`` as an ISO-8601 string with numeric offset."""
    tz = resolve_timezone(tz_name)
    local = ensure_utc(dt).astimezone(tz).replace(microsecond=0)
    return local.isoformat()


def list_builtin_timezones() -> list[str]:
    """Return sorted list of timezones guaranteed available even without system tzdata."""
    return sorted(FALLBACK_ZONES.keys())
