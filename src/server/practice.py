"""Domain logic for practice: choosing the next test and grading answers by IELTS rules."""

import re
from collections import Counter
from datetime import date, timedelta

from server.store import ToolFailure, find_test, today

RETAKE_MIN_DAYS = 14  # a retake counts only after this gap, so the student can't just remember the answers
ANSWER_SETS = {  # the only accepted answers for these types (full words, as on the official answer sheet)
    "yes_no_not_given": {"YES", "NO", "NOT GIVEN"},
    "true_false_not_given": {"TRUE", "FALSE", "NOT GIVEN"},
}
WORD_NUMBERS = {"ONE": 1, "TWO": 2, "THREE": 3}


def type_counts(test: dict) -> dict[str, int]:
    return dict(Counter(g["type"] for g in test["question_groups"] for _ in g["questions"]))


def retake_allowed_from(attempts: list[dict], test_id: str) -> date | None:
    """None if the test was never taken, else the first day a retake counts (14 days after the last try)."""
    dates = [a["date"] for a in attempts if a["test_id"] == test_id]
    return date.fromisoformat(max(dates)) + timedelta(days=RETAKE_MIN_DAYS) if dates else None


def select_test(bank: dict, attempts: list[dict], focus: list[str], diagnostic: bool,
                exclude_completed: bool) -> tuple[dict, str]:
    """Pick the next test: the diagnostic one, or the not-yet-done test with the most focus questions."""
    diagnostic_id = bank["diagnostic_test_id"]
    if diagnostic:  # taken once; after that only as a retake, 14+ days later
        allowed = retake_allowed_from(attempts, diagnostic_id)
        if allowed is None:
            return find_test(bank, diagnostic_id), "Fixed diagnostic test (the same for every student)."
        if today() < allowed:
            raise ToolFailure("DIAGNOSTIC_ALREADY_DONE", "You already took the diagnostic test. Take a new practice "
                              f"test now; the diagnostic can be retaken from {allowed}.",
                              {"retake_allowed_from": allowed.isoformat()})
        return find_test(bank, diagnostic_id), "Retake of your diagnostic test: your improvement counts half."
    done = {a["test_id"] for a in attempts}
    # The diagnostic test is reserved (only via diagnostic=true); done tests come back only as retakes
    # whose 14 days have passed, so check_answers will accept them.
    candidates = [t for t in bank["tests"] if t["test_id"] != diagnostic_id and (
        t["test_id"] not in done or (not exclude_completed and retake_allowed_from(attempts, t["test_id"]) <= today()))]
    if not focus:
        if not candidates:
            raise ToolFailure("NO_MATCHING_TEST", "All tests in the bank are already completed.",
                              {"completed": len(done)})
        return candidates[0], "No focus types given: the next test you have not done yet."

    def focus_questions(test):
        return sum(n for qtype, n in type_counts(test).items() if qtype in focus)

    best = max(candidates, key=focus_questions, default=None)  # max() keeps bank order on ties
    if best is None or focus_questions(best) == 0:
        raise ToolFailure("NO_MATCHING_TEST", "No test you have not done yet contains these question types.",
                          {"focus_question_types": focus, "completed": len(done)})
    found = {qtype: n for qtype, n in type_counts(best).items() if qtype in focus}
    return best, "Has the most questions of your focus types: " + ", ".join(f"{n} {q}" for q, n in found.items())


def public_view(test: dict) -> dict:
    """The test as the student sees it: no answers, evidence or explanations."""
    return {
        "test_id": test["test_id"], "title": test["title"], "subtitle": test["subtitle"],
        "paragraphs": test["paragraphs"],
        "question_groups": [{
            "type": g["type"], "instructions": g["instructions"], "options": g["options"],
            "summary_text": g["summary_text"],
            "questions": [{"number": q["number"], "question": q["question"], "options": q["options"]}
                          for q in g["questions"]],
        } for g in test["question_groups"]],
        "question_type_counts": type_counts(test),
    }


def word_limit(instructions: str) -> int | None:
    """'Choose NO MORE THAN TWO WORDS' -> 2, 'ONE WORD ONLY' -> 1."""
    match = re.search(r"NO MORE THAN (\w+) WORDS?|(\w+) WORDS? ONLY", instructions.upper())
    return WORD_NUMBERS.get(match.group(1) or match.group(2)) if match else None


def normalise(answer: str) -> str:
    """Case and extra spaces are ignored (and a final full stop); spelling must be exact."""
    return " ".join(answer.split()).rstrip(".").upper()


def mark(qtype: str, given: str, correct: str, limit: int | None) -> tuple[bool, str | None]:
    """Returns (correct?, note). The note explains a rule-based zero, e.g. a word-limit breach."""
    given_n, correct_n = normalise(given), normalise(correct)
    if not given_n:
        return False, "No answer."
    if qtype in ANSWER_SETS and given_n not in ANSWER_SETS[qtype]:
        return False, f"Write exactly one of: {', '.join(sorted(ANSWER_SETS[qtype]))} (no abbreviations)."
    if limit and len(given_n.split()) > limit:
        return False, f"More than {limit} word(s): in IELTS this answer scores zero."
    return given_n == correct_n, None


def grade(test: dict, answers: dict[str, str], attempts: list[dict]) -> dict:
    """Check every question of one test and build the attempt record (saved by the caller)."""
    numbers = {str(q["number"]) for g in test["question_groups"] for q in g["questions"]}
    unknown = sorted(set(answers) - numbers, key=int)
    if unknown:
        raise ToolFailure("UNKNOWN_QUESTION_NUMBER", "Some answers are for questions that are not in this test.",
                          {"unknown": unknown, "valid": sorted(numbers, key=int)})
    missing = sorted(numbers - set(answers), key=int)
    if missing:
        raise ToolFailure("MISSING_ANSWERS", 'Give an answer for every question (use "" to leave one blank).',
                          {"missing": missing})
    day = today()
    earlier = [a for a in attempts if a["test_id"] == test["test_id"]]
    if earlier:
        # A retake is allowed after a gap: it shows if the same mistakes come back.
        # (Its improvement is counted at half weight in analyse_mistakes.)
        last = earlier[-1]
        allowed_from = date.fromisoformat(last["date"]) + timedelta(days=RETAKE_MIN_DAYS)
        if day < allowed_from:
            raise ToolFailure("RETAKE_TOO_SOON", f"You did this test on {last['date']}; a retake counts only after "
                              f"{RETAKE_MIN_DAYS} days. Take a new test now.",
                              {"previous_attempt_id": last["attempt_id"], "retake_allowed_from": allowed_from.isoformat()})

    results = []
    for group in test["question_groups"]:
        limit = word_limit(group["instructions"])
        for q in group["questions"]:
            given = answers[str(q["number"])]
            ok, note = mark(group["type"], given, q["answer"], limit)
            results.append({
                "number": q["number"], "question_type": group["type"], "your_answer": given,
                "correct_answer": q["answer"], "correct": ok, "note": note,
                # explanations only for mistakes: that's what the student needs, and it saves tokens
                "explanation": None if ok else q["explanation"],
                "evidence": None if ok else q["evidence"],
            })
    same_day = sum(a["date"] == day.isoformat() for a in attempts)
    return {
        "attempt_id": f"A-{day:%Y%m%d}-{same_day + 1:03d}", "test_id": test["test_id"], "date": day.isoformat(),
        "retake_of": earlier[0]["attempt_id"] if earlier else None,  # the FIRST attempt of this test
        "correct_count": sum(r["correct"] for r in results), "total": len(results), "results": results,
    }
