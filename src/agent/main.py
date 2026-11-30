"""IELTS Reading Coach agent: one run = check answers -> analyse -> readiness -> [courses] -> plan -> answer.

Two MCP connections:
  - the custom IELTS server (HTTP; start it first:  uv run python -m server.main)
  - Microsoft Playwright MCP (stdio; started by the agent, used ONLY when a course must be searched)

Run from src/ (all student facts are required, the agent never guesses them):
  uv run python -m agent.main --target 7.5 --exam 2027-03-13 --hours 6 --budget 14000 \
      --weekday 18:00-22:00 --weekend 10:00-20:00 [--answers demo/diagnostic_answers.json] \
      [--courses] [--course-file demo/courses.json]
"""

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

from langchain.agents import create_agent
from langchain_mcp_adapters.client import MultiServerMCPClient
from langchain_mcp_adapters.tools import load_mcp_tools

from agent.course_reader import (APPROVED_COURSE_PAGES, PLAYWRIGHT_CONNECTION, SRC, make_model, print_trace,
                                 read_courses, root_cause)

IELTS_URL = os.environ.get("IELTS_SERVER_URL", "http://127.0.0.1:8000/mcp")

COACH_PROMPT = """You are an IELTS Academic Reading coach. Always use the tools; never invent scores.
The student's history is saved on the server, so steps 2 and 3 are needed EVEN IF no new answers were
submitted - you cannot know the history without calling the tools.
1. If the student submitted answers, call check_answers with exactly those answers, once.
2. Call analyse_mistakes (if it answers NOT_ENOUGH_ATTEMPTS, that is fine: continue).
3. Call assess_readiness with the student's target band, exam date and weekly hours.
Then answer in 3-5 short sentences: the new score (if any), the weak question types and the verdict.
Band values are ESTIMATES (the test bank has Passage 3 texts only)."""

PLANNER_PROMPT = """You turn the coach's results into a study plan and a clear answer for the student.
You MUST call the tools; every number in your answer must come from a tool result.
1. If course records are given: call match_courses with ALL records exactly as given (never change or
   invent prices or dates), the student's budget and exam date.
2. ALWAYS call build_study_plan with weekly_hours = recommended_weekly_hours, focus_question_types,
   current_band and target_band from the readiness result, the student's time windows and daily limits,
   course = match_courses.best (only if it is not null) and sessions_detail = "first_week".
   Do NOT pass start_date (the server uses today).
3. Call get_practice_test with the focus types and include_passage = false to name the next test.
Then write the final answer in English with exactly these five headings:
## Your level
## Weak spots
## Course
## Study plan
## Next step
Content: (1) estimated band, gap, verdict and why - say that bands are estimates; (2) weak question
types with one example mistake and why it was wrong; (3) the recommended course with reasons and
warnings and the rejected courses, OR why the course search was skipped, OR which school pages could not
be read (partial result); (4) plan totals, the sessions of the first 7 days, feasibility - if there is
not enough time give BOTH options (lower target, later exam date); (5) the next practice test id."""


def tool_calls(messages) -> dict[str, dict]:
    """The latest arguments the model sent to each tool (whether the call worked or not)."""
    return {call["name"]: call["args"] for msg in messages for call in (getattr(msg, "tool_calls", None) or [])}


# Checked in CODE after each phase. Seen in tests: the planner wrote "I built a study plan" without calling
# the tool; the coach skipped analyse_mistakes; the planner built the plan before match_courses answered.
def coach_issues(messages, answers_given: bool) -> list[str]:
    calls, ok = tool_calls(messages), tool_results(messages)
    issues = ["call check_answers with the submitted answers"] if answers_given and "check_answers" not in ok else []
    if "analyse_mistakes" not in calls:  # NOT_ENOUGH_ATTEMPTS is a fine answer, so "called" is enough
        issues.append("call analyse_mistakes")
    if "assess_readiness" not in ok:
        issues.append("call assess_readiness")
    return issues


def planner_issues(messages, courses: dict | None) -> list[str]:
    calls, ok = tool_calls(messages), tool_results(messages)
    needed = (["match_courses"] if courses and courses.get("courses") else []) + ["build_study_plan", "get_practice_test"]
    issues = [f"call {name}" for name in needed if name not in ok]
    if "match_courses" in ok and "build_study_plan" in calls:  # the plan must use the tool's best course
        best, given = ok["match_courses"]["best"], calls["build_study_plan"].get("course")
        same = (not best and not given) or (best and given and given.get("school") == best["school"]
                                            and str(given.get("start")) == best["start"])
        if not same:
            issues.append("call build_study_plan again with course = match_courses.best exactly (null if none)")
    return issues


async def run_checked(agent, messages: list, check) -> list:
    """Run an agent; if the code check finds missing or wrong tool calls, tell it exactly what to fix
    (at most 2 reminders). Returns the final messages; stops the program if it never gets it right."""
    for attempt in range(3):
        result = (await agent.ainvoke({"messages": messages}))["messages"]
        issues = check(result)
        if not issues:
            return result
        print(f"   ! code check: {'; '.join(issues)} -> asking the agent again")
        messages = result + [("user", "Fix this now: " + "; ".join(issues) + ". Then write the whole answer again "
                              "using only tool results.")]
    print_trace(result)
    raise SystemExit(f"x The agent still did not: {'; '.join(issues)}. No answer is shown.")


def tool_results(messages) -> dict[str, dict]:
    """The latest SUCCESSFUL structured result of each tool, read from the agent's tool messages.
    Code decisions use these exact values, not the model's wording."""
    found = {}
    for msg in messages:
        if msg.type != "tool" or msg.status == "error":
            continue
        artifact = msg.artifact if isinstance(msg.artifact, dict) else {}
        data = artifact.get("structured_content")
        if data is None:  # fallback: our server always sends the same JSON as text too
            try:
                data = json.loads(msg.content if isinstance(msg.content, str) else msg.content[0]["text"])
            except (ValueError, KeyError, IndexError, TypeError):
                continue
        found[msg.name] = data
    return found


async def discover(client: MultiServerMCPClient) -> list:
    """Connect to BOTH MCP servers and print what each exposes (the custom one is required)."""
    try:
        ielts_tools = await client.get_tools(server_name="ielts")
    except Exception as error:
        raise SystemExit(f"x Custom MCP server not reachable at {IELTS_URL} ({root_cause(error)}).\n"
                         "  Start it first:  uv run python -m server.main")
    print(f"IELTS MCP server ({IELTS_URL}): {len(ielts_tools)} tools: {[t.name for t in ielts_tools]}")
    try:
        async with client.session("playwright") as session:
            names = [t.name for t in await load_mcp_tools(session)]
        print(f"Playwright MCP (stdio): {len(names)} tools discovered, e.g. {names[:4]}")
    except Exception as error:
        print(f"! Playwright MCP not available ({root_cause(error)}): a course search would be skipped")
    return ielts_tools


def pick(tools: list, names: set[str]) -> list:
    return [t for t in tools if t.name in names]  # each agent gets only the tools its phase needs


async def run(args) -> None:
    model = make_model()
    client = MultiServerMCPClient({"ielts": {"transport": "streamable_http", "url": IELTS_URL},
                                   "playwright": PLAYWRIGHT_CONNECTION})
    tools = await discover(client)
    (wd_from, wd_to), (we_from, we_to) = args.weekday, args.weekend
    student = {"target_band": args.target, "exam_date": args.exam, "weekly_hours": args.hours,
               "budget_uah": args.budget, "weekday_from": wd_from, "weekday_to": wd_to,
               "weekend_from": we_from, "weekend_to": we_to,
               "max_hours_weekday": args.max_weekday, "max_hours_weekend": args.max_weekend}

    # ---- Phase 1: coach agent (check -> analyse -> readiness) ----
    print("\n[phase 1] coach agent")
    request = f"Student: {json.dumps(student)}"
    if args.answers:
        request += f"\nSubmitted answers: {Path(args.answers).read_text(encoding='utf-8')}"
    coach = create_agent(model, pick(tools, {"check_answers", "analyse_mistakes", "assess_readiness"}),
                         system_prompt=COACH_PROMPT)
    phase1 = await run_checked(coach, [("user", request)], lambda m: coach_issues(m, bool(args.answers)))
    print_trace(phase1)
    results = tool_results(phase1)
    readiness = results["assess_readiness"]
    print(f"   coach: {phase1[-1].content}")

    # ---- Code gate: Playwright ONLY when the readiness tool says a course must be searched ----
    courses = None
    if readiness["next_action"] == "search_courses" or args.courses:
        reason = "next_action=search_courses" if readiness["next_action"] == "search_courses" else "--courses"
        if args.course_file:  # replay of recorded course-reader output (no browser, no LLM)
            print(f"\n[gate] {reason} -> using recorded course records from {args.course_file}")
            courses = json.loads(Path(args.course_file).read_text(encoding="utf-8"))
        else:
            print(f"\n[gate] {reason} -> reading the approved course pages with Playwright")
            courses = await read_courses(APPROVED_COURSE_PAGES)
            saved = SRC / "scratch" / "courses.json"  # lets you replay this run: --course-file scratch/courses.json
            saved.parent.mkdir(exist_ok=True)
            saved.write_text(json.dumps(courses, indent=1, ensure_ascii=False), encoding="utf-8")
        courses = {k: courses.get(k) for k in ("courses", "failed_pages", "partial")}
        print(f"   {len(courses['courses'] or [])} course records, failed pages: "
              f"{[f['school'] for f in courses['failed_pages'] or []]}")
    else:
        print(f"\n[gate] next_action={readiness['next_action']} -> course search skipped (Playwright not used)")

    # ---- Phase 2: planner agent (match courses -> plan -> next test -> final answer) ----
    print("\n[phase 2] planner agent")
    latest = results.get("check_answers")
    if courses and not courses["courses"]:  # seen in a test: the planner sent an EMPTY list to match_courses
        courses = {**courses, "note": "No course record could be read, so do NOT call match_courses; "
                                      "say which school pages failed."}
    context = {
        "student": student, "readiness": readiness, "analysis": results.get("analyse_mistakes"),
        "latest_test_mistakes": [r for r in latest["results"] if not r["correct"]] if latest else None,
        "course_search": courses or f"skipped: next_action is {readiness['next_action']}",
    }
    # One tool call at a time: build_study_plan must wait for match_courses' best course.
    planner = create_agent(make_model(parallel_tool_calls=False),
                           pick(tools, {"match_courses", "build_study_plan", "get_practice_test"}),
                           system_prompt=PLANNER_PROMPT)
    phase2 = await run_checked(planner, [("user", json.dumps(context, ensure_ascii=False))],
                               lambda m: planner_issues(m, courses))
    print_trace(phase2)
    answer = phase2[-1].content
    out = SRC / "scratch" / "last_answer.md"
    out.parent.mkdir(exist_ok=True)
    out.write_text(answer, encoding="utf-8")
    print(f"\n{'=' * 70}\n{answer}\n{'=' * 70}\n(saved to {out.relative_to(SRC)})")


def window(text: str) -> tuple[str, str]:
    start, end = text.split("-")  # "18:00-22:00" -> ("18:00", "22:00"); the server's schema checks the format
    return start.strip(), end.strip()


class Tee:
    """Print to the console AND to scratch/last_run.log, so a run can be inspected afterwards."""

    def __init__(self, stream, path: Path):
        self.stream, self.file = stream, open(path, "w", encoding="utf-8")

    def write(self, text: str) -> int:
        self.file.write(text)
        self.file.flush()  # the log is complete even if the run is stopped with Ctrl+C
        return self.stream.write(text)

    def __getattr__(self, name):  # everything else (flush, encoding, ...) is the real console's
        return getattr(self.stream, name)


if __name__ == "__main__":
    # A Windows console (cp1251) cannot print "₴": show "?" instead of crashing at the final print.
    sys.stdout.reconfigure(errors="replace")
    (SRC / "scratch").mkdir(exist_ok=True)
    sys.stdout = Tee(sys.stdout, SRC / "scratch" / "last_run.log")
    parser = argparse.ArgumentParser(description="IELTS Reading Coach agent (custom MCP + Playwright MCP).")
    parser.add_argument("--target", type=float, required=True, help="target Reading band, e.g. 7.5")
    parser.add_argument("--exam", required=True, help="exam date YYYY-MM-DD")
    parser.add_argument("--hours", type=float, required=True, help="study hours per week you can give")
    parser.add_argument("--budget", type=int, required=True, help="course budget in UAH")
    parser.add_argument("--weekday", type=window, required=True, help="weekday study window, e.g. 18:00-22:00")
    parser.add_argument("--weekend", type=window, required=True, help="weekend study window, e.g. 10:00-20:00")
    parser.add_argument("--max-weekday", type=float, default=4, help="max study hours per weekday (default 4)")
    parser.add_argument("--max-weekend", type=float, default=6, help="max study hours per weekend day (default 6)")
    parser.add_argument("--answers", help="JSON file with submitted answers {test_id, answers}")
    parser.add_argument("--courses", action="store_true", help="search courses even if not recommended")
    parser.add_argument("--course-file", help="use recorded course records instead of Playwright")
    asyncio.run(run(parser.parse_args()))
