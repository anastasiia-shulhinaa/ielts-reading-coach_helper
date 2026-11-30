"""Domain logic for assess_readiness: estimated band, required pace and the verdict."""

import json
from datetime import date, timedelta

from server import analysis
from server.store import SRC, ToolFailure, today

BAND_TABLE_FILE = SRC / "data" / "band_table_academic.json"
BAND_WINDOW = 3          # current band = average of the last 3 attempts (one test is noisy)
MIN_TESTS_FOR_COURSES = 2  # search for courses only after at least 2 tests
DAYS_PER_MONTH = 30.44
# Required pace (bands per month) - these are assumptions:
SELF_STUDY_PACE = 0.25   # up to this pace the student can manage alone
COURSE_PACE = 0.5        # above this a course AND extra hours are needed
LONG_RUN_MONTHS = 6      # with 6+ months left a moderate gap can wait: practise, then reassess
VERDICTS = ["self_study_enough", "self_study_then_reassess", "course_recommended"]


def raw_to_band(raw40: float) -> float:
    try:
        table = json.loads(BAND_TABLE_FILE.read_text(encoding="utf-8"))["min_raw_for_band"]
    except (OSError, ValueError, KeyError) as error:
        raise ToolFailure("BAND_TABLE_UNAVAILABLE", "data/band_table_academic.json is missing or invalid.",
                          {"reason": str(error)})
    return next(band for min_raw, band in table if raw40 >= min_raw)


def counted_percent(attempt: dict, by_id: dict) -> float:
    """Score % of one attempt; a retake's improvement over its first try counts half (same rule as analysis)."""
    percent = 100 * attempt["correct_count"] / attempt["total"]
    first = by_id.get(attempt.get("retake_of"))
    if first:
        before = 100 * first["correct_count"] / first["total"]
        percent = before + max(0, percent - before) / 2 + min(0, percent - before)
    return percent


def focus_types(attempts: list[dict]) -> list[str]:
    if len(attempts) >= 2:
        return analysis.analyse(attempts, 20)["weakest_types"]
    wrong = {}
    for r in attempts[0]["results"]:  # one attempt only: the types with the most mistakes in it
        wrong[r["question_type"]] = wrong.get(r["question_type"], 0) + (not r["correct"])
    return [t for t, n in sorted(wrong.items(), key=lambda kv: -kv[1]) if n > 0][:3]


def assess(attempts: list[dict], target_band: float, exam_date: date, weekly_hours: float) -> dict:
    day = today()
    if exam_date <= day:
        raise ToolFailure("EXAM_DATE_IN_PAST", f"The exam date {exam_date} is not in the future (today is {day}).")
    if not attempts:
        raise ToolFailure("NOT_ENOUGH_ATTEMPTS", "Take at least one test first (get_practice_test with diagnostic=true).",
                          {"saved_attempts": 0})

    by_id = {a["attempt_id"]: a for a in attempts}
    percents = [counted_percent(a, by_id) for a in attempts]
    recent = percents[-BAND_WINDOW:]
    average = sum(recent) / len(recent)
    current_band = raw_to_band(average / 100 * 40)  # Passage 3 only, scaled to the 40-question table
    gap = max(0.0, target_band - current_band)
    months_left = (exam_date - day).days / DAYS_PER_MONTH
    pace = gap / months_left
    overall_trend = analysis.trend([round(p) for p in percents]) if len(attempts) >= 3 else "insufficient_data"

    # 1) The pace table.
    if gap == 0 or pace <= SELF_STUDY_PACE:
        verdict = "self_study_enough"
    elif pace <= COURSE_PACE and months_left >= LONG_RUN_MONTHS:
        verdict = "self_study_then_reassess"
    else:
        verdict = "course_recommended"
    reasons = [f"Current estimate {current_band} (average {average:.0f}% of the last {len(recent)} test(s)); "
               f"target {target_band}; gap {gap}; {months_left:.1f} months left -> needed pace {pace:.2f} band/month."]
    # 2) The trend shift: no progress after 3+ attempts -> one step toward a course.
    if gap > 0 and overall_trend in ("stuck", "worse") and verdict != VERDICTS[-1]:
        verdict = VERDICTS[VERDICTS.index(verdict) + 1]
        reasons.append(f"Your scores are {overall_trend} over {len(attempts)} attempts, so the verdict moves one step "
                       "toward a course.")
    extra_hours = verdict == "course_recommended" and pace > COURSE_PACE
    if extra_hours:
        reasons.append("The gap is large for the time left: take a course AND study more hours yourself.")
    elif verdict == "course_recommended":
        reasons.append("A course gives the structure and feedback that self-study lacks at this pace.")

    # Hours: keep the student's hours, at least 3; +50% (at least +2) when extra hours are needed.
    recommended = max(3.0, weekly_hours)
    if extra_hours:
        recommended = max(recommended * 1.5, weekly_hours + 2)
    reassess = None
    if verdict == "self_study_then_reassess":  # decide about a course when about 6 months remain
        reassess = max(day + timedelta(weeks=4), exam_date - timedelta(days=round(LONG_RUN_MONTHS * DAYS_PER_MONTH)))
    # Courses are searched only from MIN_TESTS_FOR_COURSES tests on (student's rule): one test is too noisy
    # to spend money on a course.
    next_action = "build_plan"
    if verdict == "course_recommended":
        next_action = "search_courses" if len(attempts) >= MIN_TESTS_FOR_COURSES else "take_another_test"
        if next_action == "take_another_test":
            reasons.append(f"Take {MIN_TESTS_FOR_COURSES - len(attempts)} more test(s) to confirm this before "
                           "searching for courses.")

    return {
        "verdict": verdict, "current_band": current_band, "target_band": target_band, "gap": gap,
        "weeks_left": (exam_date - day).days // 7, "months_left": round(months_left, 1),
        "required_pace": round(pace, 2), "score_trend": overall_trend, "extra_hours_needed": extra_hours,
        "recommended_weekly_hours": round(recommended, 1),
        "reassess_date": reassess.isoformat() if reassess else None,
        "focus_question_types": focus_types(attempts), "based_on_attempts": len(recent),
        "preliminary": len(attempts) < BAND_WINDOW,
        "next_action": next_action,
        "reason": " ".join(reasons), "is_estimate": True,
    }
