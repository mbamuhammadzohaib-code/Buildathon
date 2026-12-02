from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from uuid import UUID
from zoneinfo import ZoneInfo


PAKISTAN = ZoneInfo("Asia/Karachi")


def morning_in_pakistan(day: date) -> datetime:
    return datetime.combine(day, time(9), tzinfo=PAKISTAN).astimezone(timezone.utc)


def _stamp(value: datetime) -> str:
    return value.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _escape(value: str) -> str:
    return (value.replace("\\", "\\\\").replace("\r\n", "\n").replace("\r", "\n")
            .replace("\n", "\\n").replace(";", "\\;").replace(",", "\\,"))


def _fold(line: str) -> str:
    segments = []
    segment = ""
    byte_count = 0
    for char in line:
        size = len(char.encode("utf-8"))
        if byte_count + size > 75:
            segments.append(segment)
            segment = " "
            byte_count = 1
        segment += char
        byte_count += size
    return "\r\n".join([*segments, segment])


def build_calendar(
    reminder_id: UUID, provider_name: str, due_date: date, amount: Decimal,
    created_at: datetime, offset_days: list[int],
) -> str:
    due = morning_in_pakistan(due_date)
    title = _escape(f"{provider_name} bill due")
    description = _escape(f"{provider_name} utility bill · PKR {amount:,.2f}")
    lines = [
        "BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//HisaabAgent//Bill Reminder//EN", "CALSCALE:GREGORIAN",
        "BEGIN:VEVENT", f"UID:{reminder_id}@hisaabagent", f"DTSTAMP:{_stamp(created_at)}",
        f"DTSTART:{_stamp(due)}", f"SUMMARY:{title}", f"DESCRIPTION:{description}",
    ]
    for offset in offset_days:
        trigger = _stamp(due - timedelta(days=offset))
        lines.extend(["BEGIN:VALARM", "ACTION:DISPLAY", f"TRIGGER;VALUE=DATE-TIME:{trigger}",
                      f"DESCRIPTION:{title}", "END:VALARM"])
    lines.extend(["END:VEVENT", "END:VCALENDAR"])
    return "\r\n".join(map(_fold, lines)) + "\r\n"
