import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, computed_field

from .engine.ics_builder import PAKISTAN, morning_in_pakistan
from .errors import ServiceError
from .models import Provider, ReminderRequest


class ReminderAlarm(BaseModel):
    offset_days: int
    scheduled_for: datetime
    status: Literal["pending", "fired", "missed"]
    fired_at: datetime | None = None


class Reminder(BaseModel):
    id: UUID
    provider: Provider
    consumer_ref: str
    due_date: date
    amount: Decimal
    created_at: datetime
    alarms: list[ReminderAlarm]

    @computed_field
    @property
    def calendar_url(self) -> str:
        return f"/api/reminders/{self.id}/calendar.ics"


def _timestamp(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds")


class ReminderStore:
    def __init__(self, path: Path):
        self.path = path

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.path, timeout=5)
        connection.row_factory = sqlite3.Row
        try:
            connection.execute("PRAGMA foreign_keys = ON")
            with connection:
                yield connection
        finally:
            connection.close()

    def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connection() as connection:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.executescript("""
                CREATE TABLE IF NOT EXISTS reminders (
                    id TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL,
                    provider TEXT NOT NULL,
                    consumer_ref TEXT NOT NULL,
                    due_date TEXT NOT NULL,
                    amount TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE (session_id, provider, consumer_ref, due_date)
                );
                CREATE TABLE IF NOT EXISTS reminder_alarms (
                    reminder_id TEXT NOT NULL REFERENCES reminders(id) ON DELETE CASCADE,
                    offset_days INTEGER NOT NULL,
                    scheduled_for TEXT NOT NULL,
                    status TEXT NOT NULL CHECK (status IN ('pending', 'fired', 'missed')),
                    fired_at TEXT,
                    PRIMARY KEY (reminder_id, offset_days)
                );
                CREATE INDEX IF NOT EXISTS reminder_alarm_schedule ON reminder_alarms (status, scheduled_for);
            """)

    def _with_alarms(self, connection: sqlite3.Connection, row: sqlite3.Row) -> Reminder:
        alarms = connection.execute("""
            SELECT offset_days, scheduled_for, status, fired_at
            FROM reminder_alarms WHERE reminder_id = ? ORDER BY scheduled_for
        """, (row["id"],))
        data = dict(row)
        return Reminder.model_validate({**data, "alarms": [dict(alarm) for alarm in alarms]})

    def schedule(self, request: ReminderRequest, session_id: UUID, *, now: datetime | None = None) -> Reminder:
        now = now or datetime.now(timezone.utc)
        due_date = request.due_date.isoformat()
        owner = str(session_id)
        amount = f"{request.amount:.2f}"
        offsets = sorted(set(request.offset_days), reverse=True)
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("""
                SELECT * FROM reminders WHERE session_id = ? AND provider = ? AND consumer_ref = ? AND due_date = ?
            """, (owner, request.provider, request.consumer_ref, due_date)).fetchone()
            if row is not None:
                existing = self._with_alarms(connection, row)
                if row["amount"] != amount or offsets != [alarm.offset_days for alarm in existing.alarms]:
                    raise ServiceError(409, "reminder_conflict", "A reminder already exists for this bill with different details.")
                return existing
            if request.due_date < now.astimezone(PAKISTAN).date():
                raise ServiceError(422, "due_date_passed", "Enter a due date that has not passed in Pakistan.")
            reminder_id = str(uuid4())
            connection.execute("""
                INSERT INTO reminders (id, session_id, provider, consumer_ref, due_date, amount, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
            """, (reminder_id, owner, request.provider, request.consumer_ref, due_date, amount, _timestamp(now)))
            due = morning_in_pakistan(request.due_date)
            for offset in offsets:
                scheduled = due - timedelta(days=offset)
                status = "pending" if scheduled > now else "missed"
                connection.execute("""
                    INSERT INTO reminder_alarms (reminder_id, offset_days, scheduled_for, status)
                    VALUES (?, ?, ?, ?)
                """, (reminder_id, offset, _timestamp(scheduled), status))
            row = connection.execute("SELECT * FROM reminders WHERE id = ?", (reminder_id,)).fetchone()
            return self._with_alarms(connection, row)

    def get(self, reminder_id: UUID, session_id: UUID) -> Reminder:
        with self._connection() as connection:
            row = connection.execute("SELECT * FROM reminders WHERE id = ? AND session_id = ?",
                                     (str(reminder_id), str(session_id))).fetchone()
            if row is None:
                raise ServiceError(404, "reminder_not_found", "The reminder could not be found for this session.")
            return self._with_alarms(connection, row)

    def list(self, session_id: UUID) -> list[Reminder]:
        with self._connection() as connection:
            rows = connection.execute("SELECT * FROM reminders WHERE session_id = ? ORDER BY due_date, id",
                                      (str(session_id),))
            return [self._with_alarms(connection, row) for row in rows]

    def fire_due(self, now: datetime | None = None) -> int:
        stamp = _timestamp(now or datetime.now(timezone.utc))
        with self._connection() as connection:
            return connection.execute("""
                UPDATE reminder_alarms SET status = 'fired', fired_at = ?
                WHERE status = 'pending' AND scheduled_for <= ?
            """, (stamp, stamp)).rowcount
