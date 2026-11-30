"""Files the server reads and writes, the question-type list, "today", and the error type."""

import json
import os
from datetime import date
from pathlib import Path
from typing import Literal

SRC = Path(__file__).resolve().parent.parent
BANK_FILE = SRC / "data" / "tests.json"          # read-only test bank (made by tools/prepare_dataset.py)
# Course records must come from these approved school sites (the agent reads them with Playwright;
# the server checks again, so a record from any other site is refused).
APPROVED_COURSE_SITES = {"https://www.britishcouncil.org.ua", "https://greenforest.com.ua",
                         "https://grade.ua", "https://lse.ua"}
ATTEMPTS_FILE = SRC / "state" / "attempts.json"  # attempt history, written by check_answers

# The exact labels used in the dataset (counted in 200 tests by tools/prepare_dataset.py).
QuestionType = Literal[
    "yes_no_not_given", "true_false_not_given", "multiple_choice", "matching_features",
    "matching_sentence_endings", "summary_completion", "sentence_completion",
]


class ToolFailure(Exception):
    """Raised by any tool. The MCP SDK turns an exception into a result with isError=true and this
    text, so the caller gets a clear failure (never an empty "success") with a machine-readable code."""

    def __init__(self, code: str, message: str, details: dict | None = None):
        self.code = code
        super().__init__(json.dumps({"ok": False, "error": {
            "code": code, "message": message, "details": details or {}}}, ensure_ascii=False))


def today() -> date:
    """IELTS_TODAY=2026-11-27 fixes the date for demos, so results don't change from day to day."""
    return date.fromisoformat(os.environ["IELTS_TODAY"]) if os.environ.get("IELTS_TODAY") else date.today()


def load_bank() -> dict:
    try:
        return json.loads(BANK_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ToolFailure("DATA_UNAVAILABLE", "The test bank data/tests.json is missing or unreadable. "
                          "Run: uv run python -m tools.prepare_dataset", {"reason": str(error)})


def find_test(bank: dict, test_id: str) -> dict:
    for test in bank["tests"]:
        if test["test_id"] == test_id:
            return test
    raise ToolFailure("UNKNOWN_TEST_ID", f"No test with id {test_id!r} in the bank.",
                      {"known_ids_example": [t["test_id"] for t in bank["tests"][:3]]})


def load_attempts() -> list[dict]:
    if not ATTEMPTS_FILE.exists():
        return []  # no history yet is a normal, empty state - not an error
    try:
        return json.loads(ATTEMPTS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ToolFailure("STATE_UNREADABLE", "The attempt history state/attempts.json is corrupted.",
                          {"reason": str(error)})


def save_attempts(attempts: list[dict]) -> None:
    try:
        ATTEMPTS_FILE.parent.mkdir(exist_ok=True)
        tmp = ATTEMPTS_FILE.with_suffix(".tmp")  # write a copy first, so a crash can't half-write the history
        tmp.write_text(json.dumps(attempts, indent=1, ensure_ascii=False), encoding="utf-8")
        tmp.replace(ATTEMPTS_FILE)
    except OSError as error:
        raise ToolFailure("STATE_WRITE_FAILED", "The attempt could not be saved.", {"reason": str(error)})
