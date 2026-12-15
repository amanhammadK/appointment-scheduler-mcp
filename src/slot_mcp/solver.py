"""Timezone-aware free/busy interval arithmetic, conflict detection, and slot ranking."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime, timedelta, timezone

from slot_mcp.models import CandidateSlot, Conflict, Event, Interval, Participant
from slot_mcp.tz import ensure_utc, format_in_timezone, resolve_timezone


def merge_intervals(intervals: Iterable[Interval]) -> list[Interval]:
    """Merge overlapping or adjacent UTC intervals into sorted disjoint intervals."""
    sorted_iv = sorted(intervals, key=lambda iv: (iv.start, iv.end))
    if not sorted_iv:
        return []

    merged: list[Interval] = [sorted_iv[0]]
    for current in sorted_iv[1:]:
        last = merged[-1]
        if current.start <= last.end:
            merged[-1] = Interval(last.start, max(last.end, current.end))
        else:
            merged.append(current)
    return merged


def subtract_intervals(
    base: Iterable[Interval],
    busy: Iterable[Interval],
) -> list[Interval]:
    """Return all sub-intervals in ``base`` that are not covered by ``busy``."""
    base_merged = merge_intervals(base)
    busy_merged = merge_intervals(busy)
    if not base_merged or not busy_merged:
        return base_merged

    result: list[Interval] = []
    j = 0
    num_busy = len(busy_merged)

    for b in base_merged:
        cursor = b.start
        while j < num_busy and busy_merged[j].end <= cursor:
            j += 1

        k = j
        while k < num_busy and busy_merged[k].start < b.end:
            blk = busy_merged[k]
            if blk.start > cursor:
                result.append(Interval(cursor, min(blk.start, b.end)))
            cursor = max(cursor, blk.end)
            if cursor >= b.end:
                break
            k += 1

        if cursor < b.end:
            result.append(Interval(cursor, b.end))

    return result


def intersect_interval_sets(sets: list[list[Interval]]) -> list[Interval]:
    """Compute the exact intersection of N lists of intervals."""
    if not sets:
        return []
    acc = merge_intervals(sets[0])
    for nxt in sets[1:]:
        acc = _intersect_two(acc, merge_intervals(nxt))
        if not acc:
            return []
    return acc


def _intersect_two(a: list[Interval], b: list[Interval]) -> list[Interval]:
    result: list[Interval] = []
    i = j = 0
    while i < len(a) and j < len(b):
        lo = max(a[i].start, b[j].start)
        hi = min(a[i].end, b[j].end)
        if lo < hi:
            result.append(Interval(lo, hi))
        if a[i].end < b[j].end:
            i += 1
        else:
            j += 1
    return result


def expand_working_hours(
    participant: Participant,
    window_start: datetime,
    window_end: datetime,
) -> list[Interval]:
    """Expand a participant's local recurring working hours into UTC intervals within the window."""
    w_start = ensure_utc(window_start)
    w_end = ensure_utc(window_end)
    if w_start >= w_end:
        return []

    tz = resolve_timezone(participant.timezone)
    local_start_date = w_start.astimezone(tz).date() - timedelta(days=1)
    local_end_date = w_end.astimezone(tz).date() + timedelta(days=1)

    wh = participant.working_hours
    intervals: list[Interval] = []
    day = local_start_date
    while day <= local_end_date:
        if day.weekday() in wh.weekdays:
            day_start_local = datetime.combine(day, wh.start).replace(tzinfo=tz)
            day_end_local = datetime.combine(day, wh.end).replace(tzinfo=tz)
            utc_s = day_start_local.astimezone(timezone.utc)
            utc_e = day_end_local.astimezone(timezone.utc)
            clipped_s = max(utc_s, w_start)
            clipped_e = min(utc_e, w_end)
            if clipped_s < clipped_e:
                intervals.append(Interval(clipped_s, clipped_e))
        day += timedelta(days=1)

    return merge_intervals(intervals)


def _effective_blocked_interval(
    event: Event,
    participant: Participant | None,
    req_buffer_before_min: int = 0,
    req_buffer_after_min: int = 0,
) -> Interval:
    """Compute the blocked interval around ``event`` with event, participant, and new buffers.

    For a proposed slot ``[S, E)`` with required buffers ``(req_before, req_after)``:
    - Before ``event``: require ``E <= event.start - max(ev_before, req_after)``
    - After ``event``: require ``S >= event.end + max(ev_after, req_before)``
    """
    p_before = participant.buffer_before_min if participant else 0
    p_after = participant.buffer_after_min if participant else 0
    ev_before = max(event.buffer_before_min, p_before)
    ev_after = max(event.buffer_after_min, p_after)

    pad_before = max(ev_before, req_buffer_after_min)
    pad_after = max(ev_after, req_buffer_before_min)
    return Interval(
        event.start - timedelta(minutes=pad_before),
        event.end + timedelta(minutes=pad_after),
    )


def detect_conflicts(
    proposed_start: datetime,
    proposed_end: datetime,
    participants: list[Participant],
    events_by_participant: dict[str, list[Event]],
    buffer_before_min: int = 0,
    buffer_after_min: int = 0,
    exclude_event_id: str | None = None,
) -> list[Conflict]:
    """Detect conflicts between a proposed interval and participants' active events."""
    proposed = Interval(proposed_start, proposed_end)
    conflicts: list[Conflict] = []

    for participant in participants:
        for ev in events_by_participant.get(participant.id, []):
            if ev.status == "cancelled":
                continue
            if exclude_event_id is not None and ev.id == exclude_event_id:
                continue
            blocked = _effective_blocked_interval(
                ev,
                participant,
                req_buffer_before_min=buffer_before_min,
                req_buffer_after_min=buffer_after_min,
            )
            if proposed.overlaps(blocked):
                conflicts.append(
                    Conflict(
                        event_id=ev.id,
                        title=ev.title,
                        participant_id=participant.id,
                        event_start=ev.start,
                        event_end=ev.end,
                        buffered_start=blocked.start,
                        buffered_end=blocked.end,
                        overlap_minutes=proposed.overlap_minutes(blocked),
                    )
                )

    conflicts.sort(key=lambda c: (c.event_start, c.participant_id, c.event_id))
    return conflicts


def _align_to_step(dt: datetime, step_min: int) -> datetime:
    """Round a UTC datetime up to the next ``step_min`` boundary from the top of the hour."""
    utc = ensure_utc(dt).replace(second=0, microsecond=0)
    if ensure_utc(dt) > utc:
        utc += timedelta(minutes=1)
    rem = utc.minute % step_min
    if rem == 0:
        return utc
    return utc + timedelta(minutes=step_min - rem)


def _score_slot(
    slot: Interval,
    participants: list[Participant],
    busy_by_participant: dict[str, list[Interval]],
    window_start: datetime,
    window_end: datetime,
) -> tuple[float, tuple[str, ...]]:
    """Compute a deterministic 0..100 quality score and human-readable explanations for a slot."""
    reasons: list[str] = []

    # 1. Local time-of-day comfort across all participants (0..50 points)
    # Peak comfort is 10:00..15:30 local time; degrades toward early morning / late evening.
    comfort_scores: list[float] = []
    all_core = True
    for p in participants:
        tz = resolve_timezone(p.timezone)
        local_mid = (slot.start + (slot.end - slot.start) / 2).astimezone(tz)
        hour_f = local_mid.hour + local_mid.minute / 60.0
        if 10.0 <= hour_f <= 15.5:
            comfort_scores.append(50.0)
        elif 9.0 <= hour_f < 10.0 or 15.5 < hour_f <= 17.0:
            comfort_scores.append(40.0)
            all_core = False
        elif 8.0 <= hour_f < 9.0 or 17.0 < hour_f <= 18.5:
            comfort_scores.append(25.0)
            all_core = False
        else:
            comfort_scores.append(10.0)
            all_core = False

    comfort = sum(comfort_scores) / len(comfort_scores) if comfort_scores else 40.0
    if all_core and participants:
        reasons.append("core local hours for all participants")
    elif comfort >= 38.0:
        reasons.append("standard business hours")
    else:
        reasons.append("edge-of-day hours for at least one participant")

    # 2. Breathing room from nearest neighboring meeting across participants (0..25 points)
    min_gap_min: float = 120.0
    for p in participants:
        for b in busy_by_participant.get(p.id, []):
            if b.end <= slot.start:
                gap = (slot.start - b.end).total_seconds() / 60.0
                min_gap_min = min(min_gap_min, gap)
            elif b.start >= slot.end:
                gap = (b.start - slot.end).total_seconds() / 60.0
                min_gap_min = min(min_gap_min, gap)

    if min_gap_min >= 60:
        breathing = 25.0
        reasons.append("60+ min breathing room around neighboring events")
    elif min_gap_min >= 30:
        breathing = 20.0
        reasons.append("30+ min gap from adjacent events")
    elif min_gap_min >= 15:
        breathing = 14.0
    elif min_gap_min > 0:
        breathing = 8.0
    else:
        breathing = 4.0

    # 3. Clean clock boundary preference (0..10 points)
    minute = slot.start.minute
    if minute == 0:
        boundary = 10.0
        reasons.append("starts on the hour")
    elif minute == 30:
        boundary = 8.0
        reasons.append("starts on the half-hour")
    elif minute in (15, 45):
        boundary = 5.0
    else:
        boundary = 2.0

    # 4. Earliness preference within the search window (0..15 points)
    total_span = max((window_end - window_start).total_seconds(), 1.0)
    offset_ratio = min(max((slot.start - window_start).total_seconds() / total_span, 0.0), 1.0)
    earliness = 15.0 * (1.0 - offset_ratio)

    score = round(min(100.0, comfort + breathing + boundary + earliness), 2)
    return score, tuple(reasons)


def find_slots(
    participants: list[Participant],
    events_by_participant: dict[str, list[Event]],
    window_start: datetime,
    window_end: datetime,
    duration_min: int,
    step_min: int = 15,
    buffer_before_min: int = 0,
    buffer_after_min: int = 0,
    limit: int = 10,
    respect_working_hours: bool = True,
) -> list[CandidateSlot]:
    """Compute ranked available meeting slots across participants in multiple timezones."""
    if not participants:
        raise ValueError("At least one participant is required to find slots")
    if duration_min <= 0:
        raise ValueError("duration_min must be a positive integer")
    if step_min <= 0:
        raise ValueError("step_min must be a positive integer")
    if buffer_before_min < 0 or buffer_after_min < 0:
        raise ValueError("Buffer minutes must be non-negative")
    if limit <= 0:
        raise ValueError("limit must be a positive integer")

    w_start = ensure_utc(window_start)
    w_end = ensure_utc(window_end)
    if w_start >= w_end:
        raise ValueError("window_start must be strictly before window_end")

    window_iv = Interval(w_start, w_end)
    duration = timedelta(minutes=duration_min)
    step = timedelta(minutes=step_min)

    free_sets: list[list[Interval]] = []
    busy_map: dict[str, list[Interval]] = {}

    for p in participants:
        base = expand_working_hours(p, w_start, w_end) if respect_working_hours else [window_iv]

        blocked = [
            _effective_blocked_interval(
                ev,
                p,
                req_buffer_before_min=buffer_before_min,
                req_buffer_after_min=buffer_after_min,
            )
            for ev in events_by_participant.get(p.id, [])
            if ev.status != "cancelled"
        ]
        merged_blocked = merge_intervals(blocked)
        busy_map[p.id] = merged_blocked
        free_sets.append(subtract_intervals(base, merged_blocked))

    common_free = intersect_interval_sets(free_sets)
    if not common_free:
        return []

    candidates: list[CandidateSlot] = []
    seen_starts: set[datetime] = set()

    for iv in common_free:
        if iv.end - iv.start < duration:
            continue

        grid_start = _align_to_step(iv.start, step_min)
        # If the free interval starts off-grid and no grid-aligned slot fits, include iv.start
        starts_to_check: list[datetime] = []
        if grid_start + duration > iv.end:
            starts_to_check.append(iv.start)
        else:
            cursor = grid_start
            while cursor + duration <= iv.end:
                starts_to_check.append(cursor)
                cursor += step

        for cand_start in starts_to_check:
            if cand_start in seen_starts:
                continue
            seen_starts.add(cand_start)
            slot_iv = Interval(cand_start, cand_start + duration)
            score, reasons = _score_slot(
                slot_iv,
                participants=participants,
                busy_by_participant=busy_map,
                window_start=w_start,
                window_end=w_end,
            )
            local_times = {
                p.id: (
                    f"{format_in_timezone(slot_iv.start, p.timezone)} -> "
                    f"{format_in_timezone(slot_iv.end, p.timezone)} ({p.timezone})"
                )
                for p in participants
            }
            candidates.append(
                CandidateSlot(
                    start=slot_iv.start,
                    end=slot_iv.end,
                    score=score,
                    reasons=reasons,
                    local_times=local_times,
                )
            )

    candidates.sort(key=lambda c: (-c.score, c.start))
    return candidates[:limit]
