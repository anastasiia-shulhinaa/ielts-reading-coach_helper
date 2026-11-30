"""Domain logic for match_courses: check each course group against dates, budget, module and calendar."""

from datetime import date, datetime, time, timedelta

from server.calendar_reader import busy_times, clashes
from server.store import APPROVED_COURSE_SITES, ToolFailure, today

WEEKDAYS = ["MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN"]
DEFAULT_LESSON_MINUTES = 90  # used when a page shows only the start time of a lesson
MAX_CLASH_SHARE = 0.5        # a group clashing with the calendar in half of its lessons or more is rejected


def lesson_times(course: dict, start: date, end: date) -> list[tuple[datetime, datetime]]:
    """Every lesson of one group, from the weekly sessions (end time assumed when the page omits it)."""
    lessons = []
    day = start
    while day <= end:
        for s in course["sessions"]:
            if WEEKDAYS.index(s["weekday"]) == day.weekday():
                begin = datetime.combine(day, time.fromisoformat(s["start"]))
                finish = (datetime.combine(day, time.fromisoformat(s["end"])) if s["end"]
                          else begin + timedelta(minutes=DEFAULT_LESSON_MINUTES))
                lessons.append((begin, finish))
        day += timedelta(days=1)
    return lessons


def hours_per_week(course: dict) -> float | None:
    if course["sessions"]:  # lessons in any one full week (Mon 2026-01-05 .. Sun 2026-01-11)
        return round(sum((e - b).seconds for b, e in lesson_times(course, date(2026, 1, 5), date(2026, 1, 11))) / 3600, 1)
    return course["weekly_hours"]


def match(courses: list[dict], budget: int, exam_date: date, buffer_days: int, calendar_file: str,
          calendar_ics: str | None = None) -> dict:
    day = today()
    if exam_date <= day:
        raise ToolFailure("EXAM_DATE_IN_PAST", f"The exam date {exam_date} is not in the future (today is {day}).")
    for i, c in enumerate(courses):
        site = "/".join(c["source_url"].split("/")[:3])
        if site not in APPROVED_COURSE_SITES:
            raise ToolFailure("UNAPPROVED_SOURCE", f"Course {i} comes from {site}, which is not an approved school site.",
                              {"index": i, "approved": sorted(APPROVED_COURSE_SITES)})
    deadline = exam_date - timedelta(days=buffer_days)
    busy = busy_times(calendar_file, day, exam_date, calendar_ics)

    fitting, rejected, incomplete = [], [], []
    for c in courses:
        name = {"school": c["school"], "course_name": c["course_name"]}
        warnings = list(c.get("warnings") or [])
        # Course-level checks first (the same for every group).
        if c["ielts_module"] == "general":
            rejected.append({**name, "start": None, "reasons": ["General Training only, not Academic"]})
            continue
        missing = [f for f, bad in (("price", c["price_uah"] is None), ("start dates", not c["runs"])) if bad]
        if missing:
            incomplete.append({**name, "missing": missing})
            continue
        if c["price_uah"] > budget:
            rejected.append({**name, "start": None, "reasons": [f"Price {c['price_uah']} UAH is over your budget {budget}"]})
            continue
        if c["price_is_minimum"]:
            warnings.append(f"The page says 'from {c['price_uah']} UAH': the real price may be higher")
        if not c["sessions"]:
            warnings.append("Weekly schedule not stated on the page: check clashes with the school")
        elif any(s["end"] is None for s in c["sessions"]):
            warnings.append(f"Lesson end time not stated: assumed {DEFAULT_LESSON_MINUTES} minutes")

        for run in c["runs"]:  # each group (start date) is judged separately
            start = date.fromisoformat(run["start"])
            end_is_estimated = run["end"] is None
            if not end_is_estimated:
                end = date.fromisoformat(run["end"])
            elif c["duration_weeks"]:
                end = start + timedelta(days=round(c["duration_weeks"] * 7) - 1)
            else:
                incomplete.append({**name, "start": run["start"], "missing": ["end date or duration"]})
                continue
            if start < day:
                rejected.append({**name, "start": run["start"], "reasons": [f"Already started on {start}"]})
                continue
            if end > deadline:
                rejected.append({**name, "start": run["start"], "reasons": [
                    f"Ends {end}, after {deadline} ({buffer_days} days before the exam)"]})
                continue
            lessons = lesson_times(c, start, end)
            clashing = [b for b, e in lessons if clashes(b, e, busy)]
            if lessons and len(clashing) / len(lessons) >= MAX_CLASH_SHARE:
                titles = sorted({t for b, e in lessons for t in clashes(b, e, busy)})
                rejected.append({**name, "start": run["start"], "reasons": [
                    f"Clashes with your calendar ({', '.join(titles)}) in {len(clashing)} of {len(lessons)} lessons"]})
                continue
            run_warnings = warnings + ([f"{len(clashing)} of {len(lessons)} lessons clash with your calendar"]
                                       if clashing else [])
            fitting.append({
                **name, "source_url": c["source_url"], "start": start.isoformat(), "end": end.isoformat(),
                "end_is_estimated": end_is_estimated, "price_uah": c["price_uah"],
                "price_is_minimum": c["price_is_minimum"], "hours_per_week": hours_per_week(c),
                "sessions": c["sessions"], "lessons_total": len(lessons), "lessons_clashing": len(clashing),
                "reasons": [f"Ends {end}{' (start + duration)' if end_is_estimated else ''}, "
                            f"{(exam_date - end).days} days before the exam",
                            f"Within budget: {c['price_uah']} of {budget} UAH",
                            "No clashes with your calendar" if lessons and not clashing else
                            "Fits your calendar in most lessons" if lessons else "Schedule unknown"],
                "warnings": run_warnings, "evidence": c.get("evidence"),
            })
    # Best first: fewer calendar clashes, then cheaper, then finishing earlier.
    fitting.sort(key=lambda f: (f["lessons_clashing"], f["price_uah"], f["end"]))
    advice = ("Recommended: " + fitting[0]["school"] + " - " + fitting[0]["course_name"] + f" starting {fitting[0]['start']}."
              if fitting else "No course fits your dates, budget and calendar: consider a lower target band, "
                              "a later exam date, a bigger budget, or more self-study hours.")
    return {"fitting": fitting, "rejected": rejected, "incomplete": incomplete,
            "best": fitting[0] if fitting else None, "advice": advice}
