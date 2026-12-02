from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
from uuid import uuid4

import pytest

from backend.db import ReminderStore
from backend.engine.ics_builder import build_calendar
from backend.errors import ServiceError
from backend.models import ReminderRequest


def test_reminders_survive_restart_and_repeated_submission(tmp_path):
    path = tmp_path / "reminders.sqlite3"
    store = ReminderStore(path)
    store.initialize()
    owner = uuid4()
    now = datetime(2026, 12, 2, 5, tzinfo=timezone.utc)
    request = ReminderRequest(provider="lesco", consumer_ref="001", due_date="2026-12-05", amount="100", confirmed=True)
    with ThreadPoolExecutor(max_workers=4) as workers:
        reminders = list(workers.map(lambda _: store.schedule(request, owner, now=now), range(6)))
    reminder = reminders[0]
    assert all(result.id == reminder.id for result in reminders)
    assert [alarm.status for alarm in reminder.alarms] == ["missed", "pending"]
    assert reminder.alarms[1].scheduled_for == datetime(2026, 12, 4, 4, tzinfo=timezone.utc)

    reopened = ReminderStore(path)
    reopened.initialize()
    assert reopened.fire_due(datetime(2026, 12, 4, 4, tzinfo=timezone.utc)) == 1
    assert reopened.fire_due(datetime(2026, 12, 4, 4, tzinfo=timezone.utc)) == 0
    assert reopened.get(reminder.id, owner).alarms[1].status == "fired"
    with pytest.raises(ServiceError) as unauthorized:
        reopened.get(reminder.id, uuid4())
    assert unauthorized.value.status == 404
    changed = request.model_copy(update={"offset_days": [2]})
    with pytest.raises(ServiceError) as conflict:
        reopened.schedule(changed, owner, now=now)
    assert conflict.value.status == 409


def test_calendar_preserves_karachi_alarms_and_folds_encoded_text():
    now = datetime(2026, 12, 2, 5, tzinfo=timezone.utc)
    request = ReminderRequest(provider="ke", consumer_ref="001", due_date="2026-12-07", amount="1234.56", confirmed=True)
    content = build_calendar(uuid4(), "K-Electric, " + "بجلی" * 18, date(2026, 12, 7), request.amount, now, [3, 1])
    assert content.startswith("BEGIN:VCALENDAR\r\n")
    assert content.endswith("END:VCALENDAR\r\n")
    assert "DTSTART:20261207T040000Z\r\n" in content
    assert "TRIGGER;VALUE=DATE-TIME:20261204T040000Z\r\n" in content
    assert "TRIGGER;VALUE=DATE-TIME:20261206T040000Z\r\n" in content
    assert "K-Electric\\," in content
    assert "\r\n " in content
    assert all(len(line.encode("utf-8")) <= 75 for line in content.split("\r\n"))
