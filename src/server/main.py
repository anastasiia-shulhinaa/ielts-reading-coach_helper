"""IELTS Coach MCP server: a separate process the agent connects to over HTTP.

Start from src/:  uv run python -m server.main      ->  http://127.0.0.1:8000/mcp

This file holds the tool CONTRACTS (names, model-facing descriptions, input and output schemas).
The domain logic lives in practice.py / analysis.py; files and errors in store.py.
"""

from datetime import date, time, timedelta
from typing import Annotated, Literal

from mcp.server.fastmcp import FastMCP
from pydantic import BaseModel, Field

from server import analysis, planner, practice, readiness
from server import courses as courses_logic
from server.store import QuestionType, find_test, load_attempts, load_bank, save_attempts

mcp = FastMCP(
    "ielts-coach",
    instructions="Tools for IELTS Academic Reading practice: tests, answer checking and progress analysis. "
                 "Errors come back with isError=true and a JSON body {ok: false, error: {code, message, details}}.",
    host="127.0.0.1",
    port=8000,
)


# ---------- shared output pieces ----------

class Option(BaseModel):
    label: str
    text: str


class Paragraph(BaseModel):
    label: str = Field(description="Paragraph letter, e.g. 'A'")
    text: str


# ---------- get_practice_test ----------

class PublicQuestion(BaseModel):
    number: int = Field(description="Question number, 27-40 (Passage 3 numbering)")
    question: str
    options: list[Option] = Field(description="Choices for multiple-choice questions, else empty")


class PublicGroup(BaseModel):
    type: QuestionType
    instructions: str = Field(description="As in the exam, incl. word limits like 'NO MORE THAN TWO WORDS'")
    options: list[Option] = Field(description="Shared list for matching / summary word bank, else empty")
    summary_text: str = Field(description="Summary with gaps [37] for summary_completion, else empty")
    questions: list[PublicQuestion]


class PracticeTest(BaseModel):
    ok: Literal[True] = True
    test_id: str = Field(description="Pass this id to check_answers")
    title: str
    subtitle: str
    paragraphs: list[Paragraph] = Field(description="The passage; empty if include_passage=false")
    question_groups: list[PublicGroup] = Field(description="The questions; empty if include_passage=false")
    question_type_counts: dict[str, int] = Field(description="Questions per type, e.g. {'yes_no_not_given': 5}")
    selection_reason: str = Field(description="Why this test was chosen")


@mcp.tool()
def get_practice_test(
    focus_question_types: Annotated[list[QuestionType], Field(
        max_length=3, description="Weak types to practise (use weakest_types from analyse_mistakes). "
                                  "Empty = the next test not done yet.")] = [],
    diagnostic: Annotated[bool, Field(
        description="true = the fixed diagnostic test (ignores focus). It can be taken ONCE; later it is only "
                    "offered as a retake 14+ days after the first try (error DIAGNOSTIC_ALREADY_DONE before)")] = False,
    exclude_completed: Annotated[bool, Field(
        description="true = skip tests already in the history; false = allow a retake "
                    "(check_answers accepts it only 14+ days after the last attempt)")] = True,
    include_passage: Annotated[bool, Field(
        description="false = only id, title, question types and reason (enough to NAME the next test; "
                    "the ~12 000-character passage and questions are left out)")] = True,
) -> PracticeTest:
    """Select a new IELTS Academic Reading practice test (one Passage 3 text, 13-14 questions) from the
    local bank. Prefers tests with the most questions of the given focus types. Returns the passage and
    questions WITHOUT answers (or only a summary with include_passage=false). Read-only: nothing is
    saved. Do not use this to check answers (use check_answers)."""
    bank = load_bank()
    test, reason = practice.select_test(bank, load_attempts(), focus_question_types, diagnostic, exclude_completed)
    view = practice.public_view(test)
    if not include_passage:  # a short result: less text for the model to read, fewer mistakes, cheaper
        view.update(paragraphs=[], question_groups=[])
    return PracticeTest(**view, selection_reason=reason)


# ---------- check_answers ----------

class QuestionResult(BaseModel):
    number: int
    question_type: QuestionType
    your_answer: str
    correct_answer: str
    correct: bool
    note: str | None = Field(description="Rule-based reason for a zero, e.g. word limit or abbreviation")
    explanation: str | None = Field(description="Why the correct answer is correct (wrong answers only)")
    evidence: str | None = Field(description="Quote from the passage, or 'none' for NOT GIVEN (wrong only)")


class CheckedAttempt(BaseModel):
    ok: Literal[True] = True
    attempt_id: str = Field(description="Saved attempt id, A-YYYYMMDD-NNN")
    test_id: str
    date: str = Field(description="YYYY-MM-DD")
    retake_of: str | None = Field(description="attempt_id of the first attempt of this test if this is a retake "
                                              "(its improvement counts half in analyse_mistakes), else null")
    correct_count: int
    total: int
    score_percent: int
    results: list[QuestionResult]
    wrong_by_type: dict[str, int] = Field(description="Mistakes per question type in this attempt")


@mcp.tool()
def check_answers(
    test_id: Annotated[str, Field(pattern=r"^b\d{3}_\d{2}$", description="test_id from get_practice_test")],
    answers: Annotated[dict[str, Annotated[str, Field(max_length=100)]], Field(
        min_length=1, max_length=20,
        description='Question number -> the student\'s answer, e.g. {"27": "B", "31": "NOT GIVEN", '
                    '"37": "nerve cells"}. Every question must be present; "" = left blank.')],
) -> CheckedAttempt:
    """Grade the student's answers for one Reading test using IELTS rules (spelling must be exact, case
    ignored; word limits from the instructions; YES/NO/NOT GIVEN and TRUE/FALSE/NOT GIVEN in full words).
    Returns per-question results with explanations for mistakes and SAVES the attempt to the history.
    Call once per submitted attempt. A retake of a test already done is accepted only 14+ days after the
    last attempt; its improvement counts half in the progress analysis."""
    bank, attempts = load_bank(), load_attempts()
    attempt = practice.grade(find_test(bank, test_id), answers, attempts)
    save_attempts(attempts + [attempt])
    wrong = {}
    for r in attempt["results"]:
        if not r["correct"]:
            wrong[r["question_type"]] = wrong.get(r["question_type"], 0) + 1
    return CheckedAttempt(**attempt, score_percent=round(100 * attempt["correct_count"] / attempt["total"]),
                          wrong_by_type=wrong)


# ---------- analyse_mistakes ----------

class TypeStats(BaseModel):
    question_type: QuestionType
    accuracy_history: list[int] = Field(description="Accuracy % per analysed attempt that had this type, oldest "
                                                    "first; a retake's improvement over its first try counts half")
    answered: int = Field(description="Questions of this type answered in the analysed attempts")
    accuracy: int = Field(description="Accuracy % for this type in the analysed attempts")
    trend: Literal["improving", "stuck", "worse", "insufficient_data"] = Field(
        description="Older half vs newer half of its attempts: +-10 points = improving/worse")
    mistakes_all_attempts: int = Field(description="Wrong answers of this type in ALL saved attempts")
    answered_all_attempts: int = Field(description="Questions of this type answered in ALL saved attempts")
    weakness_score: int = Field(description="Smoothed error rate % over all attempts: (mistakes + 5 x the "
                                            "student's average error rate) / (answered + 5). Higher = weaker")


class ExampleMistake(BaseModel):
    question_type: QuestionType
    test_id: str
    number: int
    your_answer: str
    correct_answer: str
    explanation: str | None


class MistakeAnalysis(BaseModel):
    ok: Literal[True] = True
    attempts_analysed: int
    retakes_in_analysis: int = Field(description="How many analysed attempts were retakes (improvement halved)")
    by_type: list[TypeStats] = Field(description="Weakest first (highest weakness_score)")
    weakest_types: list[QuestionType] = Field(
        description="Up to 3 types with the highest weakness_score (smoothed error rate over ALL saved "
                    "attempts), weakest first - pass to get_practice_test as focus")
    example_mistakes: list[ExampleMistake] = Field(description="Latest mistake of each weak type")


@mcp.tool()
def analyse_mistakes(
    last_n_attempts: Annotated[int, Field(ge=2, le=20, description="How many recent attempts to analyse")] = 5,
) -> MistakeAnalysis:
    """Analyse the student's Reading attempts by question type: accuracy per recent attempt, a trend
    per type (improving, stuck, worse, insufficient_data), and the weakest types (highest smoothed error
    rate across all saved attempts) with example mistakes. Retakes count, but their improvement counts half.
    Use after check_answers and before choosing the next test or building a plan. Needs at least 2 saved
    attempts (after the first attempt use wrong_by_type from check_answers)."""
    return MistakeAnalysis(**analysis.analyse(load_attempts(), last_n_attempts))


# ---------- assess_readiness ----------

Band = Annotated[float, Field(ge=4.0, le=9.0, multiple_of=0.5)]


class Readiness(BaseModel):
    ok: Literal[True] = True
    verdict: Literal["self_study_enough", "self_study_then_reassess", "course_recommended"]
    current_band: float = Field(description="ESTIMATED Reading band from the last 3 attempts (Passage 3 only)")
    target_band: float
    gap: float = Field(description="target - current, 0 if already reached")
    weeks_left: int
    months_left: float
    required_pace: float = Field(description="gap / months_left, bands per month")
    score_trend: Literal["improving", "stuck", "worse", "insufficient_data"] = Field(
        description="Trend of the total score over all attempts (needs 3+)")
    extra_hours_needed: bool = Field(description="true: course AND more self-study hours (pace > 0.5)")
    recommended_weekly_hours: float = Field(description="Self-study hours per week to use in build_study_plan")
    reassess_date: str | None = Field(description="For self_study_then_reassess: when to assess again")
    focus_question_types: list[QuestionType] = Field(description="Weakest types - pass to build_study_plan")
    based_on_attempts: int
    preliminary: bool = Field(description="true if fewer than 3 attempts: treat the verdict as a first estimate")
    next_action: Literal["search_courses", "take_another_test", "build_plan"] = Field(
        description="search_courses only with a course verdict AND 2+ tests; take_another_test = course verdict "
                    "after 1 test (confirm first)")
    reason: str
    is_estimate: Literal[True] = True


@mcp.tool()
def assess_readiness(
    target_band: Annotated[Band, Field(description="Target IELTS Academic READING band, 4.0-9.0 in 0.5 steps")],
    exam_date: Annotated[date, Field(description="Exam date YYYY-MM-DD, in the future")],
    weekly_hours: Annotated[float, Field(ge=1, le=40, description="Hours per week the student can study now")],
) -> Readiness:
    """Estimate the student's current IELTS Academic Reading band from saved attempts (an ESTIMATE: the
    bank has Passage 3 tests only), compare it with the target and the time left, and return a verdict:
    self_study_enough, self_study_then_reassess or course_recommended (plus extra_hours_needed).
    Rule: required pace = gap / months left; <=0.25 band/month self-study, <=0.5 with 6+ months left
    self-study then reassess, otherwise a course; no progress after 3+ attempts moves one step toward a
    course. Search for courses ONLY when next_action is search_courses (needs 2+ tests; after 1 test it is
    take_another_test). Works from 1 attempt (preliminary)."""
    return Readiness(**readiness.assess(load_attempts(), target_band, exam_date, weekly_hours))


# ---------- match_courses ----------

HHMM = Annotated[str, Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$", description="HH:MM")]
# An uploaded calendar is sent as TEXT (the client reads the file); the server never writes it to disk.
CalendarText = Annotated[str | None, Field(
    max_length=500_000, description="Text of an uploaded .ics calendar (e.g. a Google Calendar export); "
                                    "if given, it is used instead of calendar_file")]
Weekday = Literal["MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN"]


class Session(BaseModel):
    weekday: Weekday
    start: HHMM
    end: HHMM | None = Field(description="null if the page shows only the start time")


class Run(BaseModel):
    start: date = Field(description="Group start date")
    end: date | None = Field(description="Group end date if stated on the page, else null")


class CourseRecord(BaseModel):
    """One course as extracted from an approved school page (the course reader's output format)."""
    school: str
    course_name: str
    source_url: str = Field(description="Page the facts come from; must be an approved school site")
    price_uah: Annotated[int, Field(ge=0)] | None = Field(description="Whole-course price, null if not stated")
    price_is_minimum: bool = Field(description="true for 'from ... UAH'")
    runs: list[Run] = Field(description="One entry per group; empty if no dates are stated")
    duration_weeks: Annotated[float, Field(gt=0, le=104)] | None
    sessions: list[Session] = Field(description="Weekly lessons; empty if not stated")
    weekly_hours: float | None = None
    ielts_module: Literal["academic", "general", "both", "unknown"]
    warnings: list[str] = Field(default=[], description="Notes from the course reader, passed on to the student")
    evidence: dict[str, str | None] | None = Field(default=None, description="Quotes from the page (traceability)")


class FittingCourse(BaseModel):
    school: str
    course_name: str
    source_url: str
    start: str
    end: str
    end_is_estimated: bool = Field(description="true = start + duration (the page gives no end date)")
    price_uah: int
    price_is_minimum: bool
    hours_per_week: float | None
    sessions: list[Session]
    lessons_total: int
    lessons_clashing: int = Field(description="Lessons that overlap events in the student's calendar")
    reasons: list[str]
    warnings: list[str]
    evidence: dict[str, str | None] | None


class RejectedCourse(BaseModel):
    school: str
    course_name: str
    start: str | None = Field(description="The rejected group, or null if the whole course is rejected")
    reasons: list[str]


class IncompleteCourse(BaseModel):
    school: str
    course_name: str
    start: str | None = None
    missing: list[str]


class CourseMatch(BaseModel):
    ok: Literal[True] = True
    fitting: list[FittingCourse] = Field(description="Groups that fit, best first (fewer clashes, cheaper, earlier)")
    rejected: list[RejectedCourse]
    incomplete: list[IncompleteCourse] = Field(description="Not enough facts to decide (e.g. no price)")
    best: FittingCourse | None = Field(description="First fitting group, or null if none fits")
    advice: str = Field(description="Recommendation, or what to change when nothing fits")


@mcp.tool()
def match_courses(
    courses: Annotated[list[CourseRecord], Field(min_length=1, max_length=30,
                                                 description="Course records read from the approved pages")],
    budget_uah: Annotated[int, Field(gt=0, description="Maximum the student can pay for one course, UAH")],
    exam_date: Annotated[date, Field(description="Exam date YYYY-MM-DD")],
    buffer_days: Annotated[int, Field(ge=0, le=60, description="Course must end this many days before the exam")] = 7,
    calendar_file: Annotated[str, Field(pattern=r"^[\w-]+\.ics$",
                                        description="Calendar file name inside data/")] = "calendar.ics",
    calendar_ics: CalendarText = None,
) -> CourseMatch:
    """Check IELTS course records (extracted from approved school pages) against the student's exam date,
    budget, IELTS module and calendar. Each group (start date) is judged separately: rejected if General
    only, over budget, already started, ending later than exam_date - buffer_days, or clashing with the
    calendar in half of its lessons or more. Records without a price, start date or end/duration are
    'incomplete'. Returns fitting groups ranked best first, rejected and incomplete ones with reasons.
    Never invent missing prices or dates - pass null."""
    data = courses_logic.match([c.model_dump(mode="json") for c in courses], budget_uah, exam_date,
                               buffer_days, calendar_file, calendar_ics)
    return CourseMatch(**data)


# ---------- build_study_plan ----------

class PlanCourse(BaseModel):
    """The chosen course group - pass match_courses.best (extra fields are ignored)."""
    school: str
    course_name: str
    start: date
    end: date
    sessions: list[Session] = Field(description="Weekly lessons; an end time of null is taken as 90 minutes")


class PlanSession(BaseModel):
    date: str
    start: str
    end: str
    kind: Literal["self_study", "course", "homework", "mock_test"]
    focus: QuestionType | None = Field(description="Question type practised (self_study only)")
    activity: str


class PlanTotals(BaseModel):
    self_study_hours: float
    course_hours: float
    homework_hours: float
    mock_test_hours: float
    weeks: int


class Feasibility(BaseModel):
    needed_hours: float = Field(description="Self-study + homework hours the plan should contain")
    planned_hours: float = Field(description="Hours that fit into free time within the daily limits")
    share_percent: int
    enough_time: bool = Field(description="true if at least 95% of the needed hours fit")
    lower_target_band: float | None = Field(description="If not enough: reachable band = current + share x gap "
                                                        "(nearest 0.5); null if that is still the target or "
                                                        "current_band/target_band were not given")
    later_exam_date: str | None = Field(description="If not enough: exam date that gives time for all hours")
    advice: str


class StudyPlan(BaseModel):
    ok: Literal[True] = True
    plan_id: str
    start: str
    exam_date: str
    sessions: list[PlanSession] = Field(description="Dated sessions in order: all of them, or only the first "
                                                    "7 days with sessions_detail=first_week")
    total_sessions: int = Field(description="Sessions in the whole saved plan (also when only the first week is shown)")
    totals: PlanTotals
    focus_sessions: dict[str, int] = Field(description="Self-study sessions per focus type (3:2:1 weighting)")
    feasibility: Feasibility = Field(description="Do the needed hours fit? If not: lower target OR later exam")
    warnings: list[str] = Field(description="Weeks where not all hours fit, course lessons that clash, ...")


@mcp.tool()
def build_study_plan(
    exam_date: Annotated[date, Field(description="Exam date YYYY-MM-DD")],
    weekly_hours: Annotated[float, Field(ge=1, le=40, description="Self-study hours per week "
                                         "(use recommended_weekly_hours from assess_readiness)")],
    focus_question_types: Annotated[list[QuestionType], Field(min_length=1, max_length=3,
                                    description="Weakest types first (from assess_readiness/analyse_mistakes)")],
    weekday_from: Annotated[HHMM, Field(description="Mon-Fri: no sessions before this time (ASK the student)")],
    weekday_to: Annotated[HHMM, Field(description="Mon-Fri: no sessions after this time (ASK the student)")],
    weekend_from: Annotated[HHMM, Field(description="Sat-Sun: no sessions before this time (ASK the student)")],
    weekend_to: Annotated[HHMM, Field(description="Sat-Sun: no sessions after this time (ASK the student)")],
    max_hours_weekday: Annotated[float, Field(ge=0.5, le=8, description="Most study hours on a weekday, "
                                              "lessons included (time for sleep, food, rest)")] = 4,
    max_hours_weekend: Annotated[float, Field(ge=0.5, le=8, description="Most study hours on a weekend day")] = 6,
    start_date: Annotated[date | None, Field(description="First day of the plan; default today")] = None,
    session_minutes: Annotated[int, Field(ge=30, le=120, description="Length of one study session")] = 60,
    course: Annotated[PlanCourse | None, Field(description="Chosen course (match_courses.best) or null")] = None,
    homework_hours_per_week: Annotated[float, Field(ge=0, le=10, description="Only while the course runs")] = 2,
    current_band: Annotated[Band | None, Field(description="From assess_readiness; enables lower_target_band")] = None,
    target_band: Annotated[Band | None, Field(description="The student's target band")] = None,
    calendar_file: Annotated[str, Field(pattern=r"^[\w-]+\.ics$", description="Calendar file in data/")] = "calendar.ics",
    calendar_ics: CalendarText = None,
    sessions_detail: Annotated[Literal["all", "first_week"], Field(
        description="first_week = return only the sessions of the first 7 days (the totals, feasibility and "
                    "the SAVED plan still cover the whole period); all = every session")] = "all",
) -> StudyPlan:
    """Build a dated IELTS Reading study plan from start_date until the exam, using only free time from the
    student's calendar, inside the weekday/weekend time windows and daily hour limits (lessons included).
    Self-study sessions are weighted 3:2:1 toward the focus types; the last 14 days are full timed mock
    tests. If a course is given, its lessons are blocked and homework is added; self-study hours stay the
    same. If the needed hours do not fit, feasibility proposes a lower target band OR a later exam date
    (proportional rule). SAVES the whole plan to state/plan.json (replacing the previous plan)."""
    plan = planner.build(
        exam_date, weekly_hours, focus_question_types, start_date, session_minutes,
        (time.fromisoformat(weekday_from), time.fromisoformat(weekday_to)),
        (time.fromisoformat(weekend_from), time.fromisoformat(weekend_to)), max_hours_weekday, max_hours_weekend,
        course.model_dump(mode="json") if course else None, homework_hours_per_week, calendar_file, calendar_ics,
        current_band, target_band)
    sessions = plan["sessions"]
    if sessions_detail == "first_week":  # a short result for the agent; the file keeps every session
        week_end = (date.fromisoformat(plan["start"]) + timedelta(days=6)).isoformat()
        sessions = [s for s in sessions if s["date"] <= week_end]
    return StudyPlan(**{k: v for k, v in plan.items() if k not in ("created", "course", "sessions")},
                     sessions=sessions, total_sessions=len(plan["sessions"]))


if __name__ == "__main__":
    mcp.run(transport="streamable-http")
