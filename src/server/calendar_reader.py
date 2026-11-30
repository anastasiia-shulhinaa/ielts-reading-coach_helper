"""Read the student's busy time from an .ics file (a Google Calendar export).

Uses two packages: icalendar (parses .ics) and recurring-ical-events (expands repeating events such as
"every Wednesday", including exceptions). Times are converted to Europe/Kyiv local time.
"""

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import icalendar
import recurring_ical_events

from server.store import SRC, ToolFailure

KYIV = ZoneInfo("Europe/Kyiv")
CALENDAR_DIR = SRC / "data"  # only files in this folder can be read (no arbitrary paths)


def local(value) -> datetime:
    """An all-day event has a date, a timed event a datetime; both become naive Kyiv local time."""
    if not isinstance(value, datetime):
        return datetime.combine(value, time())
    return value.astimezone(KYIV).replace(tzinfo=None) if value.tzinfo else value


def busy_times(file_name: str, start: date, end: date, content: str | None = None) -> list[tuple]:
    """All busy intervals (start, end, title) between start and end (inclusive), sorted.
    content = the text of an uploaded .ics (sent by the client); otherwise the file data/<file_name>."""
    source = "the uploaded calendar" if content else f"data/{file_name}"
    if content is None:
        path = CALENDAR_DIR / file_name
        if not path.exists():
            raise ToolFailure("CALENDAR_NOT_FOUND", f"No calendar file data/{file_name}.", {"file": file_name})
        content = path.read_text(encoding="utf-8")
    try:
        calendar = icalendar.Calendar.from_ical(content)
        events = recurring_ical_events.of(calendar).between(start, end + timedelta(days=1))
        busy = [(local(e["DTSTART"].dt), local(e["DTEND"].dt), str(e.get("SUMMARY", "busy"))) for e in events]
    except Exception as error:  # broken file: report it, don't crash
        raise ToolFailure("CALENDAR_UNREADABLE", f"{source} is not a valid .ics calendar.", {"reason": str(error)})
    return sorted(busy)


def clashes(begin: datetime, finish: datetime, busy: list[tuple[datetime, datetime, str]]) -> list[str]:
    """Titles of busy events that overlap [begin, finish)."""
    return [title for b_start, b_end, title in busy if b_start < finish and begin < b_end]
