"""SQLite-backed calendar storage with atomic conflict-checked bookings."""

from __future__ import annotations

import sqlite3
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from slot_mcp.ics import export_ics as render_ics
from slot_mcp.ics import parse_ics
from slot_mcp.models import (
    CandidateSlot,
    Conflict,
    ConflictError,
    Event,
    NotFoundError,
    Participant,
    WorkingHours,
)
from slot_mcp.solver import detect_conflicts
from slot_mcp.solver import find_slots as solve_slots
from slot_mcp.tz import ensure_utc, format_utc, parse_iso_datetime, validate_timezone

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS participants (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    email TEXT NOT NULL DEFAULT '',
    timezone TEXT NOT NULL,
    work_start TEXT NOT NULL,
    work_end TEXT NOT NULL,
    work_days TEXT NOT NULL,
    buffer_before_min INTEGER NOT NULL DEFAULT 0,
    buffer_after_min INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS events (
    id TEXT PRIMARY KEY,
    uid TEXT UNIQUE NOT NULL,
    title TEXT NOT NULL,
    start_utc TEXT NOT NULL,
    end_utc TEXT NOT NULL,
    timezone TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'confirmed',
    description TEXT NOT NULL DEFAULT '',
    location TEXT NOT NULL DEFAULT '',
    buffer_before_min INTEGER NOT NULL DEFAULT 0,
    buffer_after_min INTEGER NOT NULL DEFAULT 0,
    source TEXT NOT NULL DEFAULT 'manual',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS event_attendees (
    event_id TEXT NOT NULL,
    participant_id TEXT NOT NULL,
    PRIMARY KEY (event_id, participant_id),
    FOREIGN KEY (event_id) REFERENCES events(id) ON DELETE CASCADE,
    FOREIGN KEY (participant_id) REFERENCES participants(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_events_time ON events(start_utc, end_utc);
CREATE INDEX IF NOT EXISTS idx_event_attendees_participant ON event_attendees(participant_id);
"""


class CalendarStore:
    """SQLite persistence layer and transactional scheduler coordinator."""

    def __init__(self, db_path: str | Path = ":memory:") -> None:
        self.db_path = str(db_path)
        self._persistent_conn: sqlite3.Connection | None = None
        if self.db_path == ":memory:":
            self._persistent_conn = self._open_connection()
            self._init_schema(self._persistent_conn)
        else:
            parent = Path(self.db_path).expanduser().resolve().parent
            parent.mkdir(parents=True, exist_ok=True)
            with self._connect() as conn:
                self._init_schema(conn)

    def _open_connection(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=30.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        if self.db_path != ":memory:":
            conn.execute("PRAGMA journal_mode = WAL")
        return conn

    def _init_schema(self, conn: sqlite3.Connection) -> None:
        conn.executescript(_SCHEMA_SQL)

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        if self._persistent_conn is not None:
            yield self._persistent_conn
            return
        conn = self._open_connection()
        try:
            yield conn
        finally:
            conn.close()

    @contextmanager
    def _write_transaction(self) -> Iterator[sqlite3.Connection]:
        """Acquire a SQLite write lock (``BEGIN IMMEDIATE``) for atomic conflict checks."""
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise

    def close(self) -> None:
        if self._persistent_conn is not None:
            self._persistent_conn.close()
            self._persistent_conn = None

    # ------------------------------------------------------------------
    # Participants
    # ------------------------------------------------------------------
    def upsert_participant(
        self,
        participant_id: str,
        name: str,
        timezone_name: str = "UTC",
        email: str = "",
        working_hours: str = "09:00-17:00",
        working_days: str | list[int] | list[str] = "mon-fri",
        buffer_before_min: int = 0,
        buffer_after_min: int = 0,
    ) -> Participant:
        wh = WorkingHours.from_strings(working_hours, working_days)
        participant = Participant(
            id=participant_id.strip(),
            name=name.strip(),
            timezone=timezone_name,
            email=email.strip(),
            working_hours=wh,
            buffer_before_min=buffer_before_min,
            buffer_after_min=buffer_after_min,
        )
        now = format_utc(datetime.now(timezone.utc))
        with self._write_transaction() as conn:
            conn.execute(
                """
                INSERT INTO participants (
                    id, name, email, timezone, work_start, work_end, work_days,
                    buffer_before_min, buffer_after_min, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    name = excluded.name,
                    email = excluded.email,
                    timezone = excluded.timezone,
                    work_start = excluded.work_start,
                    work_end = excluded.work_end,
                    work_days = excluded.work_days,
                    buffer_before_min = excluded.buffer_before_min,
                    buffer_after_min = excluded.buffer_after_min
                """,
                (
                    participant.id,
                    participant.name,
                    participant.email,
                    participant.timezone,
                    participant.working_hours.start_str,
                    participant.working_hours.end_str,
                    participant.working_hours.days_str,
                    participant.buffer_before_min,
                    participant.buffer_after_min,
                    now,
                ),
            )
        return participant

    def get_participant(self, participant_id: str) -> Participant:
        with self._connect() as conn:
            return self._get_participant_conn(conn, participant_id)

    def _get_participant_conn(self, conn: sqlite3.Connection, participant_id: str) -> Participant:
        row = conn.execute(
            "SELECT * FROM participants WHERE id = ?",
            (participant_id,),
        ).fetchone()
        if row is None:
            raise NotFoundError(f"Participant not found: {participant_id!r}")
        return self._row_to_participant(row)

    def list_participants(self) -> list[Participant]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM participants ORDER BY id ASC").fetchall()
        return [self._row_to_participant(r) for r in rows]

    def delete_participant(self, participant_id: str) -> bool:
        with self._write_transaction() as conn:
            cur = conn.execute("DELETE FROM participants WHERE id = ?", (participant_id,))
            return cur.rowcount > 0

    @staticmethod
    def _row_to_participant(row: sqlite3.Row) -> Participant:
        wh = WorkingHours.from_strings(f"{row['work_start']}-{row['work_end']}", row["work_days"])
        return Participant(
            id=row["id"],
            name=row["name"],
            email=row["email"],
            timezone=row["timezone"],
            working_hours=wh,
            buffer_before_min=int(row["buffer_before_min"]),
            buffer_after_min=int(row["buffer_after_min"]),
        )

    # ------------------------------------------------------------------
    # Events & Queries
    # ------------------------------------------------------------------
    def _fetch_attendees(self, conn: sqlite3.Connection, event_id: str) -> tuple[str, ...]:
        rows = conn.execute(
            "SELECT participant_id FROM event_attendees WHERE event_id = ? ORDER BY participant_id",
            (event_id,),
        ).fetchall()
        return tuple(r["participant_id"] for r in rows)

    def _row_to_event(self, conn: sqlite3.Connection, row: sqlite3.Row) -> Event:
        return Event(
            id=row["id"],
            uid=row["uid"],
            title=row["title"],
            start=parse_iso_datetime(row["start_utc"]),
            end=parse_iso_datetime(row["end_utc"]),
            timezone=row["timezone"],
            status=row["status"],
            attendees=self._fetch_attendees(conn, row["id"]),
            description=row["description"],
            location=row["location"],
            buffer_before_min=int(row["buffer_before_min"]),
            buffer_after_min=int(row["buffer_after_min"]),
            source=row["source"],
            created_at=parse_iso_datetime(row["created_at"]),
            updated_at=parse_iso_datetime(row["updated_at"]),
        )

    def get_event(self, event_id: str) -> Event:
        with self._connect() as conn:
            return self._get_event_conn(conn, event_id)

    def _get_event_conn(self, conn: sqlite3.Connection, event_id: str) -> Event:
        row = conn.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
        if row is None:
            raise NotFoundError(f"Event not found: {event_id!r}")
        return self._row_to_event(conn, row)

    def list_events(
        self,
        participant_id: str | None = None,
        window_start: datetime | None = None,
        window_end: datetime | None = None,
        include_cancelled: bool = False,
    ) -> list[Event]:
        with self._connect() as conn:
            return self._list_events_conn(
                conn,
                participant_id=participant_id,
                window_start=window_start,
                window_end=window_end,
                include_cancelled=include_cancelled,
            )

    def _list_events_conn(
        self,
        conn: sqlite3.Connection,
        participant_id: str | None = None,
        window_start: datetime | None = None,
        window_end: datetime | None = None,
        include_cancelled: bool = False,
    ) -> list[Event]:
        clauses: list[str] = []
        params: list[Any] = []
        join = ""

        if participant_id is not None:
            join = "INNER JOIN event_attendees ea ON ea.event_id = e.id"
            clauses.append("ea.participant_id = ?")
            params.append(participant_id)
        if not include_cancelled:
            clauses.append("e.status != 'cancelled'")
        if window_start is not None:
            clauses.append("e.end_utc > ?")
            params.append(format_utc(window_start))
        if window_end is not None:
            clauses.append("e.start_utc < ?")
            params.append(format_utc(window_end))

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT DISTINCT e.* FROM events e {join} {where_sql} ORDER BY e.start_utc ASC"
        rows = conn.execute(sql, params).fetchall()
        return [self._row_to_event(conn, r) for r in rows]

    def _load_participants_and_events(
        self,
        conn: sqlite3.Connection,
        attendee_ids: list[str],
    ) -> tuple[list[Participant], dict[str, list[Event]]]:
        unique_ids = list(dict.fromkeys(a.strip() for a in attendee_ids if a.strip()))
        if not unique_ids:
            raise ValueError("At least one attendee participant_id is required")
        participants = [self._get_participant_conn(conn, pid) for pid in unique_ids]
        events_by_p: dict[str, list[Event]] = {}
        for p in participants:
            events_by_p[p.id] = self._list_events_conn(
                conn, participant_id=p.id, include_cancelled=False
            )
        return participants, events_by_p

    # ------------------------------------------------------------------
    # Scheduling Operations
    # ------------------------------------------------------------------
    def check_conflicts(
        self,
        attendees: list[str],
        start: datetime,
        end: datetime,
        buffer_before_min: int = 0,
        buffer_after_min: int = 0,
        exclude_event_id: str | None = None,
    ) -> list[Conflict]:
        with self._connect() as conn:
            participants, events_by_p = self._load_participants_and_events(conn, attendees)
        return detect_conflicts(
            proposed_start=start,
            proposed_end=end,
            participants=participants,
            events_by_participant=events_by_p,
            buffer_before_min=buffer_before_min,
            buffer_after_min=buffer_after_min,
            exclude_event_id=exclude_event_id,
        )

    def find_slots(
        self,
        attendees: list[str],
        window_start: datetime,
        window_end: datetime,
        duration_min: int,
        step_min: int = 15,
        buffer_before_min: int = 0,
        buffer_after_min: int = 0,
        limit: int = 10,
        respect_working_hours: bool = True,
    ) -> list[CandidateSlot]:
        with self._connect() as conn:
            participants, events_by_p = self._load_participants_and_events(conn, attendees)
        return solve_slots(
            participants=participants,
            events_by_participant=events_by_p,
            window_start=window_start,
            window_end=window_end,
            duration_min=duration_min,
            step_min=step_min,
            buffer_before_min=buffer_before_min,
            buffer_after_min=buffer_after_min,
            limit=limit,
            respect_working_hours=respect_working_hours,
        )

    def book_slot(
        self,
        title: str,
        attendees: list[str],
        start: datetime,
        end: datetime,
        timezone_name: str = "UTC",
        description: str = "",
        location: str = "",
        buffer_before_min: int = 0,
        buffer_after_min: int = 0,
        allow_conflicts: bool = False,
        status: str = "confirmed",
        uid: str | None = None,
        source: str = "manual",
    ) -> Event:
        """Atomically verify conflicts and book a new event inside ``BEGIN IMMEDIATE``."""
        if not title.strip():
            raise ValueError("Event title cannot be empty")
        tz_valid = validate_timezone(timezone_name)
        s_utc = ensure_utc(start)
        e_utc = ensure_utc(end)
        if s_utc >= e_utc:
            raise ValueError("Event start must be strictly before end")
        if buffer_before_min < 0 or buffer_after_min < 0:
            raise ValueError("Buffer minutes must be non-negative")

        event_id = f"evt_{uuid.uuid4().hex[:12]}"
        event_uid = uid or f"{event_id}@slot-mcp"
        now = format_utc(datetime.now(timezone.utc))

        with self._write_transaction() as conn:
            participants, events_by_p = self._load_participants_and_events(conn, attendees)
            if not allow_conflicts and status != "cancelled":
                conflicts = detect_conflicts(
                    proposed_start=s_utc,
                    proposed_end=e_utc,
                    participants=participants,
                    events_by_participant=events_by_p,
                    buffer_before_min=buffer_before_min,
                    buffer_after_min=buffer_after_min,
                )
                if conflicts:
                    raise ConflictError(conflicts)

            conn.execute(
                """
                INSERT INTO events (
                    id, uid, title, start_utc, end_utc, timezone, status,
                    description, location, buffer_before_min, buffer_after_min,
                    source, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event_id,
                    event_uid,
                    title.strip(),
                    format_utc(s_utc),
                    format_utc(e_utc),
                    tz_valid,
                    status,
                    description,
                    location,
                    buffer_before_min,
                    buffer_after_min,
                    source,
                    now,
                    now,
                ),
            )
            for p in participants:
                conn.execute(
                    "INSERT INTO event_attendees (event_id, participant_id) VALUES (?, ?)",
                    (event_id, p.id),
                )
            return self._get_event_conn(conn, event_id)

    def reschedule_event(
        self,
        event_id: str,
        new_start: datetime,
        new_end: datetime,
        timezone_name: str | None = None,
        allow_conflicts: bool = False,
    ) -> Event:
        """Atomically move an existing active event to a new time window."""
        s_utc = ensure_utc(new_start)
        e_utc = ensure_utc(new_end)
        if s_utc >= e_utc:
            raise ValueError("New start must be strictly before new end")

        with self._write_transaction() as conn:
            existing = self._get_event_conn(conn, event_id)
            if existing.status == "cancelled":
                raise ValueError(f"Cannot reschedule cancelled event {event_id!r}")

            tz_final = validate_timezone(timezone_name) if timezone_name else existing.timezone
            if existing.attendees and not allow_conflicts:
                participants, events_by_p = self._load_participants_and_events(
                    conn, list(existing.attendees)
                )
                conflicts = detect_conflicts(
                    proposed_start=s_utc,
                    proposed_end=e_utc,
                    participants=participants,
                    events_by_participant=events_by_p,
                    buffer_before_min=existing.buffer_before_min,
                    buffer_after_min=existing.buffer_after_min,
                    exclude_event_id=existing.id,
                )
                if conflicts:
                    raise ConflictError(conflicts)

            now = format_utc(datetime.now(timezone.utc))
            conn.execute(
                """
                UPDATE events
                SET start_utc = ?, end_utc = ?, timezone = ?, updated_at = ?
                WHERE id = ?
                """,
                (format_utc(s_utc), format_utc(e_utc), tz_final, now, event_id),
            )
            return self._get_event_conn(conn, event_id)

    def cancel_event(self, event_id: str, reason: str = "") -> Event:
        """Mark an event as cancelled so it no longer blocks availability."""
        with self._write_transaction() as conn:
            existing = self._get_event_conn(conn, event_id)
            new_desc = existing.description
            if reason.strip():
                note = f"Cancelled: {reason.strip()}"
                new_desc = f"{existing.description}\n{note}".strip()
            now = format_utc(datetime.now(timezone.utc))
            conn.execute(
                (
                    "UPDATE events SET status = 'cancelled', description = ?, "
                    "updated_at = ? WHERE id = ?"
                ),
                (new_desc, now, event_id),
            )
            return self._get_event_conn(conn, event_id)

    # ------------------------------------------------------------------
    # RFC 5545 .ics Import / Export
    # ------------------------------------------------------------------
    def import_ics(
        self,
        ics_text: str,
        participant_id: str | None = None,
        default_timezone: str = "UTC",
        window_start: datetime | None = None,
        window_end: datetime | None = None,
    ) -> dict[str, Any]:
        """Import RFC 5545 VEVENT entries into SQLite, matching or auto-linking participants."""
        parsed = parse_ics(
            ics_text,
            default_timezone=default_timezone,
            window_start=window_start,
            window_end=window_end,
        )

        imported: list[Event] = []
        skipped_transparent = 0

        with self._write_transaction() as conn:
            if participant_id is not None:
                self._get_participant_conn(conn, participant_id)

            email_to_pid: dict[str, str] = {}
            all_pids: set[str] = set()
            for row in conn.execute("SELECT id, email FROM participants").fetchall():
                all_pids.add(row["id"])
                if row["email"]:
                    email_to_pid[row["email"].lower()] = row["id"]

            now = format_utc(datetime.now(timezone.utc))
            for item in parsed:
                if item.transparent:
                    skipped_transparent += 1
                    continue

                linked: list[str] = []
                if participant_id is not None:
                    linked.append(participant_id)
                for att in item.attendees:
                    low = att.lower()
                    if low in email_to_pid:
                        linked.append(email_to_pid[low])
                    elif att in all_pids:
                        linked.append(att)
                    elif "@" in att and att.split("@", 1)[0] in all_pids:
                        linked.append(att.split("@", 1)[0])
                unique_linked = list(dict.fromkeys(linked))

                existing_row = conn.execute(
                    "SELECT id FROM events WHERE uid = ?",
                    (item.uid,),
                ).fetchone()
                if existing_row is not None:
                    ev_id = existing_row["id"]
                    conn.execute(
                        """
                        UPDATE events
                        SET title = ?, start_utc = ?, end_utc = ?, timezone = ?, status = ?,
                            description = ?, location = ?, source = 'ics', updated_at = ?
                        WHERE id = ?
                        """,
                        (
                            item.title,
                            format_utc(item.start),
                            format_utc(item.end),
                            item.timezone,
                            item.status,
                            item.description,
                            item.location,
                            now,
                            ev_id,
                        ),
                    )
                else:
                    ev_id = f"evt_{uuid.uuid4().hex[:12]}"
                    conn.execute(
                        """
                        INSERT INTO events (
                            id, uid, title, start_utc, end_utc, timezone, status,
                            description, location, buffer_before_min, buffer_after_min,
                            source, created_at, updated_at
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, 'ics', ?, ?)
                        """,
                        (
                            ev_id,
                            item.uid,
                            item.title,
                            format_utc(item.start),
                            format_utc(item.end),
                            item.timezone,
                            item.status,
                            item.description,
                            item.location,
                            now,
                            now,
                        ),
                    )

                for pid in unique_linked:
                    conn.execute(
                        (
                            "INSERT OR IGNORE INTO event_attendees "
                            "(event_id, participant_id) VALUES (?, ?)"
                        ),
                        (ev_id, pid),
                    )

                imported.append(self._get_event_conn(conn, ev_id))

        return {
            "imported_count": len(imported),
            "skipped_transparent": skipped_transparent,
            "events": [e.to_dict() for e in imported],
        }

    def export_ics(
        self,
        participant_id: str | None = None,
        window_start: datetime | None = None,
        window_end: datetime | None = None,
        include_cancelled: bool = False,
    ) -> str:
        """Export matching stored events to RFC 5545 ``VCALENDAR`` text."""
        events = self.list_events(
            participant_id=participant_id,
            window_start=window_start,
            window_end=window_end,
            include_cancelled=include_cancelled,
        )
        return render_ics(events)
