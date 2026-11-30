"""Domain logic for build_study_plan: put sessions into the student's free time until the exam."""

import json
import math
from datetime import date, datetime, time, timedelta

from server.calendar_reader import busy_times, clashes
from server.courses import lesson_times
from server.store import SRC, ToolFailure, today

PLAN_FILE = SRC / "state" / "plan.json"
MOCK_DAYS = 14             # the last two weeks: full timed tests instead of type practice
FOCUS_WEIGHTS = [3, 2, 1]  # weakest type gets 3 sessions for every 2 of the second and 1 of the third
ENOUGH_SHARE = 0.95        # if at least 95% of the needed hours fit, the plan is "enough"


def focus_cycle(types: list[str]) -> list[str]:
    """[A, B, C] -> A B C A B A: each type in proportion to its weight, alternating."""
    pool = [t for t, w in zip(types, FOCUS_WEIGHTS) for _ in range(w)]
    cycle, counts = [], {t: 0 for t in types}
    while pool:
        best = min(pool, key=lambda t: (counts[t] / FOCUS_WEIGHTS[types.index(t)], types.index(t)))
        pool.remove(best)
        cycle.append(best)
        counts[best] += 1
    return cycle


def free_slot(day: date, minutes: int, window: tuple[time, time], busy: list) -> tuple | None:
    """The earliest free slot of this length inside the day's window (checked every 15 minutes)."""
    begin = datetime.combine(day, window[0])
    while begin + timedelta(minutes=minutes) <= datetime.combine(day, window[1]):
        finish = begin + timedelta(minutes=minutes)
        if not clashes(begin, finish, busy):
            return begin, finish
        begin += timedelta(minutes=15)
    return None


def feasibility(needed: int, planned: int, start: date, exam_date: date,
                current_band: float | None, target_band: float | None, limits: str) -> dict:
    """Proportional rule: if only X% of the needed hours fit, only X% of the gap can be closed in time,
    OR the same work needs 1/X of the time (a later exam date)."""
    share = planned / needed if needed else 1.0
    result = {"needed_hours": round(needed / 60, 1), "planned_hours": round(planned / 60, 1),
              "share_percent": round(100 * share), "enough_time": share >= ENOUGH_SHARE,
              "lower_target_band": None, "later_exam_date": None}
    if result["enough_time"]:
        result["advice"] = "Enough time: the needed study hours fit into your free time."
        return result
    later = start + timedelta(days=math.ceil((exam_date - start).days / max(share, 0.05)))
    result["later_exam_date"] = later.isoformat()
    options = [f"move the exam to {later} or later"]
    if current_band is not None and target_band is not None and target_band > current_band:
        # Nearest 0.5 (student's choice): 93% of a 1.5 gap = 1.4 -> 1.5, so the target can stay.
        # (floor(x + 0.5), not round(): Python's round() sends a half to the even number, round(2.5) == 2)
        reachable = current_band + math.floor(share * (target_band - current_band) * 2 + 0.5) / 2
        if reachable < target_band:
            result["lower_target_band"] = reachable
            options.insert(0, f"aim for band {reachable} instead of {target_band}")
    result["advice"] = (f"Only {result['share_percent']}% of the needed study hours fit into your free time "
                        f"({limits}). Options: " + " OR ".join(options)
                        + "; or free up time in your calendar.")
    return result


def build(exam_date: date, weekly_hours: float, focus: list[str], start: date | None, minutes: int,
          weekday_window: tuple[time, time], weekend_window: tuple[time, time], max_weekday_h: float,
          max_weekend_h: float, course: dict | None, homework_hours: float, calendar_file: str,
          calendar_ics: str | None, current_band: float | None, target_band: float | None) -> dict:
    day0 = today()
    start = start or day0
    if exam_date <= day0:
        raise ToolFailure("EXAM_DATE_IN_PAST", f"The exam date {exam_date} is not in the future (today is {day0}).")
    if start < day0 or start >= exam_date:
        raise ToolFailure("INVALID_PERIOD", "start_date must be between today and the day before the exam.",
                          {"today": day0.isoformat(), "exam_date": exam_date.isoformat()})
    for name, (a, b) in (("weekday", weekday_window), ("weekend", weekend_window)):
        if datetime.combine(day0, a) + timedelta(minutes=minutes) > datetime.combine(day0, b):
            raise ToolFailure("INVALID_TIME_WINDOW", f"The {name} window {a:%H:%M}-{b:%H:%M} is shorter than one "
                              f"{minutes}-minute session.", {"window": name})
    last_day = exam_date - timedelta(days=1)
    busy = busy_times(calendar_file, start, last_day, calendar_ics)
    sessions, warnings, used = [], [], {}  # used = study minutes per day, for the daily limit

    def is_weekend(d: date) -> bool:
        return d.weekday() >= 5

    def limit(d: date) -> float:  # daily limit in minutes: time is also needed for sleep, food and rest
        return (max_weekend_h if is_weekend(d) else max_weekday_h) * 60

    if course:  # course lessons are fixed: put them in the plan, block the time, count them in the limit
        c_start, c_end = max(date.fromisoformat(course["start"]), start), date.fromisoformat(course["end"])
        for begin, finish in lesson_times(course, c_start, min(c_end, last_day)):
            hit = clashes(begin, finish, busy)
            if hit:
                warnings.append(f"Course lesson on {begin:%Y-%m-%d %H:%M} clashes with: {', '.join(hit)}")
            d = begin.date()
            used[d] = used.get(d, 0) + (finish - begin).seconds // 60
            if used[d] > limit(d):
                warnings.append(f"Course lessons alone exceed your daily limit on {d}")
            sessions.append({"date": d.isoformat(), "start": f"{begin:%H:%M}", "end": f"{finish:%H:%M}",
                             "kind": "course", "focus": None, "activity": f"{course['course_name']} lesson ({course['school']})"})
            busy.append((begin, finish, "course"))

    cycle, turn, needed, planned = focus_cycle(focus), 0, 0, 0
    week_start = start
    while week_start <= last_day:
        days = [week_start + timedelta(days=i) for i in range(7) if week_start + timedelta(days=i) <= last_day]
        in_course = bool(course) and any(date.fromisoformat(course["start"]) <= d <= date.fromisoformat(course["end"])
                                         for d in days)
        # Quotas are scaled for a short last week; homework only while the course runs.
        todo = ["homework"] * round(homework_hours * 60 / minutes * len(days) / 7 if in_course else 0) \
            + ["self_study"] * round(weekly_hours * 60 / minutes * len(days) / 7)
        wanted, placed_any = len(todo), True
        while todo and placed_any:  # one session per day per round, so the week is spread evenly
            placed_any = False
            for d in days:
                if not todo or used.get(d, 0) + minutes > limit(d):
                    continue
                slot = free_slot(d, minutes, weekend_window if is_weekend(d) else weekday_window, busy)
                if not slot:
                    continue
                kind = todo.pop(0)
                if kind == "self_study" and (exam_date - d).days <= MOCK_DAYS:
                    kind, topic, activity = "mock_test", None, "Full timed Reading test + review of every mistake"
                elif kind == "homework":
                    topic, activity = None, "Course homework"
                else:
                    topic = cycle[turn % len(cycle)]
                    turn += 1
                    activity = f"Practice test focused on {topic} + review of the explanations"
                sessions.append({"date": d.isoformat(), "start": f"{slot[0]:%H:%M}", "end": f"{slot[1]:%H:%M}",
                                 "kind": kind, "focus": topic, "activity": activity})
                busy.append((slot[0], slot[1], "study"))
                used[d] = used.get(d, 0) + minutes
                placed_any = True
        if todo:
            warnings.append(f"Week of {week_start}: only {(wanted - len(todo)) * minutes / 60:g} of "
                            f"{wanted * minutes / 60:g} h fit into your free time")
        needed, planned = needed + wanted * minutes, planned + (wanted - len(todo)) * minutes
        week_start += timedelta(days=7)

    if not any(s["kind"] != "course" for s in sessions):
        raise ToolFailure("NO_FREE_TIME", "No free time found for study sessions in this period.",
                          {"weekday_window": f"{weekday_window[0]:%H:%M}-{weekday_window[1]:%H:%M}",
                           "weekend_window": f"{weekend_window[0]:%H:%M}-{weekend_window[1]:%H:%M}"})
    sessions.sort(key=lambda s: (s["date"], s["start"]))

    def hours(kind):
        return round(sum((datetime.strptime(s["end"], "%H:%M") - datetime.strptime(s["start"], "%H:%M")).seconds
                         for s in sessions if s["kind"] == kind) / 3600, 1)

    plan = {
        "plan_id": f"P-{day0:%Y%m%d}", "created": day0.isoformat(), "start": start.isoformat(),
        "exam_date": exam_date.isoformat(), "course": course, "sessions": sessions,
        "totals": {"self_study_hours": hours("self_study"), "course_hours": hours("course"),
                   "homework_hours": hours("homework"), "mock_test_hours": hours("mock_test"),
                   "weeks": -(-(exam_date - start).days // 7)},
        "focus_sessions": {t: sum(s["focus"] == t for s in sessions) for t in focus},
        "feasibility": feasibility(needed, planned, start, exam_date, current_band, target_band,
                                   f"daily limit {max_weekday_h:g} h on weekdays, {max_weekend_h:g} h at weekends"),
        "warnings": warnings,
    }
    try:
        PLAN_FILE.parent.mkdir(exist_ok=True)
        PLAN_FILE.write_text(json.dumps(plan, indent=1, ensure_ascii=False), encoding="utf-8")
    except OSError as error:
        raise ToolFailure("STATE_WRITE_FAILED", "The plan could not be saved.", {"reason": str(error)})
    return plan
