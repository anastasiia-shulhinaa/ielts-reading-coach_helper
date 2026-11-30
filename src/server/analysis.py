"""Domain logic for analyse_mistakes: accuracy per question type over recent attempts and its trend."""

from collections import Counter

from server.store import ToolFailure

TREND_POINTS = 10  # change of at least 10 accuracy points between older and newer attempts = a real trend
PRIOR_QUESTIONS = 5  # weakness smoothing: about one question group (tests have 4-6 questions per type)


def trend(history: list[int]) -> str:
    """Per attempt, not per week: compare the average of the older half with the newer half.
    One unusually bad test in the middle does not flip the result."""
    if len(history) < 2:
        return "insufficient_data"  # the type appeared in only one attempt
    half = len(history) // 2
    older, newer = history[:half], history[-half:]
    change = sum(newer) / len(newer) - sum(older) / len(older)
    if change >= TREND_POINTS:
        return "improving"
    if change <= -TREND_POINTS:
        return "worse"
    return "stuck"


def accuracy_by_type(attempt: dict) -> dict[str, int]:
    stats = {}
    for r in attempt["results"]:
        correct, answered = stats.get(r["question_type"], (0, 0))
        stats[r["question_type"]] = (correct + r["correct"], answered + 1)
    return {qtype: round(100 * c / n) for qtype, (c, n) in stats.items()}


def counted_accuracy(attempt: dict, by_id: dict[str, dict]) -> dict[str, int]:
    """A retake is a test the student has seen before, so an improvement on it counts HALF:
    first time 40%, retake 100% -> counted as 40 + 60/2 = 70%. A drop counts in full (a real warning)."""
    accuracy = accuracy_by_type(attempt)
    first = by_id.get(attempt.get("retake_of"))
    if not first:
        return accuracy
    before = accuracy_by_type(first)
    return {qtype: (before[qtype] + max(0, acc - before[qtype]) // 2 + min(0, acc - before[qtype]))
            if qtype in before else acc for qtype, acc in accuracy.items()}


def analyse(attempts: list[dict], last_n: int) -> dict:
    if len(attempts) < 2:
        raise ToolFailure("NOT_ENOUGH_ATTEMPTS", "Need at least 2 saved attempts to see a trend; "
                          "after one attempt use wrong_by_type from check_answers.",
                          {"saved_attempts": len(attempts)})
    by_id = {a["attempt_id"]: a for a in attempts}
    recent = attempts[-last_n:]  # history is saved in time order; trends use only recent attempts

    # Weakness over ALL saved tests = a SMOOTHED error rate. A plain mistake count favours frequent types
    # (yes_no_not_given is ~4x more common than true_false_not_given); a plain rate over-reacts to a type
    # seen only once. So each type starts with PRIOR_QUESTIONS "pretend" answers at the student's average.
    all_mistakes = Counter(r["question_type"] for a in attempts for r in a["results"] if not r["correct"])
    all_answered = Counter(r["question_type"] for a in attempts for r in a["results"])
    average_error = sum(all_mistakes.values()) / sum(all_answered.values())

    def weakness_score(qtype: str) -> int:
        return round(100 * (all_mistakes[qtype] + PRIOR_QUESTIONS * average_error)
                     / (all_answered[qtype] + PRIOR_QUESTIONS))

    def weakness(qtype: str) -> tuple:  # higher score first; on a tie, more mistakes first
        return -weakness_score(qtype), -all_mistakes[qtype]

    by_type = {}
    for attempt in recent:
        for qtype, acc in counted_accuracy(attempt, by_id).items():
            t = by_type.setdefault(qtype, {"history": [], "answered": 0, "mistakes": 0})
            t["history"].append(acc)
        for r in attempt["results"]:
            by_type[r["question_type"]]["answered"] += 1
            by_type[r["question_type"]]["mistakes"] += not r["correct"]

    rows = [{
        "question_type": qtype, "accuracy_history": t["history"], "answered": t["answered"],
        "accuracy": round(100 * (t["answered"] - t["mistakes"]) / t["answered"]), "trend": trend(t["history"]),
        "mistakes_all_attempts": all_mistakes[qtype], "answered_all_attempts": all_answered[qtype],
        "weakness_score": weakness_score(qtype),
    } for qtype, t in by_type.items()]
    rows.sort(key=lambda r: weakness(r["question_type"]))  # weakest first
    weakest = sorted(all_mistakes, key=weakness)[:3]
    examples = []
    for qtype in weakest:  # the most recent mistake of each weak type, to show the student
        for attempt in reversed(attempts):
            wrong = next((r for r in attempt["results"] if r["question_type"] == qtype and not r["correct"]), None)
            if wrong:
                examples.append({"question_type": qtype, "test_id": attempt["test_id"], "number": wrong["number"],
                                 "your_answer": wrong["your_answer"], "correct_answer": wrong["correct_answer"],
                                 "explanation": wrong["explanation"]})
                break
    return {"attempts_analysed": len(recent), "retakes_in_analysis": sum(bool(a.get("retake_of")) for a in recent),
            "by_type": rows, "weakest_types": weakest, "example_mistakes": examples}
