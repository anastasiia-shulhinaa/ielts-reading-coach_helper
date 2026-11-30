"""Download IELTS Reading tests from the open dataset and save a small curated bank.

Source: https://huggingface.co/datasets/irfanhossainsust/ielts-style-reading-passage3 (MIT).
The tests are AI-generated "Passage 3 style" tests (13-14 questions each), not real IELTS papers.

1. Download 200 rows through Hugging Face's public rows API (2 requests, standard library only).
2. Print one row's structure and count every question-type label, so the enum is based on real data.
3. Pick a balanced set of tests + one fixed diagnostic test -> data/tests.json.

Run from src/:  uv run python -m tools.prepare_dataset
"""

import json
import urllib.request
from collections import Counter
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent
OUT = SRC / "data" / "tests.json"
API = ("https://datasets-server.huggingface.co/rows?dataset=irfanhossainsust/ielts-style-reading-passage3"
       "&config=tests&split=train&offset={offset}&length=100")
BANK_SIZE = 25
TESTS_PER_TYPE = 8  # how many tests we try to pick for each question type


def download(rows: int = 200) -> list[dict]:
    tests = []
    for offset in range(0, rows, 100):  # the API returns at most 100 rows per request
        with urllib.request.urlopen(API.format(offset=offset), timeout=60) as response:
            tests += [r["row"] for r in json.load(response)["rows"]]
    return tests


def show_structure(test: dict) -> None:
    group = test["question_groups"][0]
    print(f"One row = one test: id={test['id']}, difficulty={test['difficulty']}, "
          f"{len(test['paragraphs'])} paragraphs, {test['num_questions']} questions in "
          f"{len(test['question_groups'])} groups")
    print("  test fields:    ", list(test))
    print("  group fields:   ", list(group))
    print("  question fields:", list(group["questions"][0]))


def count_labels(tests: list[dict]) -> Counter:
    counts = Counter(g["type"] for t in tests for g in t["question_groups"] for _ in g["questions"])
    print(f"\nQuestion-type labels in {len(tests)} tests (number of questions):")
    for label, n in counts.most_common():
        example = next(q for t in tests for g in t["question_groups"] if g["type"] == label
                       for q in g["questions"])
        print(f"  {label:28} {n:5}   e.g. answer {example['answer']!r}")
    return counts


def keep_needed_fields(test: dict) -> dict:
    """Drop fields the server never uses (paraphrase pairs, distractor notes) to keep the file small."""
    return {
        "test_id": test["id"], "title": test["title"], "subtitle": test["subtitle"],
        "difficulty": test["difficulty"], "paragraphs": test["paragraphs"],
        "question_groups": [{
            "type": g["type"], "instructions": g["instructions"], "options": g["options"],
            "summary_text": g["summary_text"],
            "questions": [{k: q[k] for k in ("number", "question", "options", "answer",
                                             "evidence", "paragraph", "explanation")}
                          for q in g["questions"]],
        } for g in test["question_groups"]],
    }


def pick_bank(tests: list[dict], labels: list[str]) -> list[dict]:
    """Rarest types first, so every type gets enough tests; same input -> same bank."""
    chosen = []
    for label in sorted(labels, key=lambda l: sum(l in {g["type"] for g in t["question_groups"]} for t in tests)):
        with_label = [t for t in tests if label in {g["type"] for g in t["question_groups"]}]
        have = sum(label in {g["type"] for g in t["question_groups"]} for t in chosen)
        for t in with_label:
            if have >= TESTS_PER_TYPE or len(chosen) >= BANK_SIZE:
                break
            if t not in chosen:
                chosen.append(t)
                have += 1
    return chosen


def main() -> None:
    tests = download()
    show_structure(tests[0])
    labels = list(count_labels(tests))
    bank = pick_bank(tests, labels)
    # Diagnostic = the first "standard" test with 3 different question types (fixed for the demo).
    diagnostic = next(t for t in bank if t["difficulty"] == "standard" and
                      len({g["type"] for g in t["question_groups"]}) == 3)
    print(f"\nBank: {len(bank)} tests; diagnostic test: {diagnostic['id']} "
          f"({', '.join(g['type'] for g in diagnostic['question_groups'])})")
    bank_counts = Counter(g["type"] for t in bank for g in t["question_groups"])
    print("Tests per type in the bank:", dict(bank_counts))

    # One test per line: a small, readable git diff instead of thousands of indented lines.
    OUT.parent.mkdir(exist_ok=True)
    lines = [json.dumps(keep_needed_fields(t), ensure_ascii=False) for t in bank]
    OUT.write_text('{"source": "irfanhossainsust/ielts-style-reading-passage3 (MIT, AI-generated)",\n'
                   f' "diagnostic_test_id": "{diagnostic["id"]}",\n'
                   ' "tests": [\n' + ",\n".join(lines) + "\n]}\n", encoding="utf-8")
    print(f"Saved -> {OUT.relative_to(SRC)} ({OUT.stat().st_size // 1024} KB)")


if __name__ == "__main__":
    main()
