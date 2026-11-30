"""Course reader: an LLM agent reads the approved IELTS course pages through Playwright MCP
and turns each page into structured course records.

Run from src/:  uv run python -m agent.course_reader [--pages URL ...]
"""

import argparse
import sys
import asyncio
import json
import os
import re
from datetime import date
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv
from langchain.agents import create_agent
from langchain.agents.structured_output import ProviderStrategy
from langchain_mcp_adapters.client import MultiServerMCPClient
from langchain_mcp_adapters.tools import load_mcp_tools
from langchain_openai import ChatOpenAI
from mcp.types import CallToolResult, TextContent
from pydantic import BaseModel, Field

SRC = Path(__file__).resolve().parent.parent

# The only pages the agent may read. Keys are short school names used in file names and reports.
APPROVED_COURSE_PAGES = {
    "british_council": "https://www.britishcouncil.org.ua/english/courses-adults/ielts",
    "green_forest": "https://greenforest.com.ua/courses/anhliiska-online",
    "grade": "https://grade.ua/doroslym/pidgotovka-ielts/",
    # Group list with dates. The English version: the Ukrainian one never drew its list in our browser.
    "lse": "https://lse.ua/en/groups/filters/type_direction=ielts/",
}

# Sites = "https://site" without the path. The agent may only navigate inside these 4 sites.
APPROVED_SITES = {"/".join(url.split("/")[:3]) for url in APPROVED_COURSE_PAGES.values()}

# How we start Playwright MCP. The version is pinned so the tool contracts don't change under us.
# --isolated: browser profile only in memory (no saved logins/cookies).
# --viewport-size: fixed desktop window, so the page layout is the same on every run.
# No --headless: British Council refuses invisible browsers (net::ERR_HTTP2_PROTOCOL_ERROR).
# No --allowed-origins: it blocked the scripts Green Forest needs (from Google, TikTok, ...),
#   so the IELTS card stayed hidden and the page took 54 s. The site rule is checked in code instead.
# The command can be overridden from the environment (used in the demo to break the start-up).
PLAYWRIGHT_COMMAND = os.environ.get("PLAYWRIGHT_COMMAND", "npx")
PLAYWRIGHT_ARGS = ["-y", "@playwright/mcp@0.0.86", "--isolated", "--viewport-size", "1920x1080"]

# Safety rule enforced in code: the agent only gets tools that READ pages, with only these arguments.
# No click / type / fill_form tools -> it cannot fill forms, log in, book or pay.
# browser_snapshot gets no arguments: otherwise the model passed filename/depth/target and got
# a file path or a cut-down page instead of the full page text.
ALLOWED_ARGS = {"browser_navigate": {"url"}, "browser_snapshot": set(), "browser_close": set()}


def limit_tool(tool):
    """Hide the arguments the model must not use (it only sees the allowed ones)."""
    allowed = ALLOWED_ARGS[tool.name]
    schema = dict(tool.args_schema)
    schema["properties"] = {k: v for k, v in schema.get("properties", {}).items() if k in allowed}
    schema["required"] = [k for k in schema.get("required", []) if k in allowed]
    tool.args_schema = schema
    return tool


async def guard_tool_call(request, handler):
    """Interceptor: runs before every Playwright call.
    1) drops any argument that is not allowed; 2) refuses navigation outside the approved sites."""
    allowed = ALLOWED_ARGS.get(request.name, set())
    args = {k: v for k, v in request.args.items() if k in allowed}
    if request.name == "browser_navigate":
        site = "/".join(str(args.get("url", "")).split("/")[:3])
        if site not in APPROVED_SITES:
            return CallToolResult(isError=True, content=[TextContent(
                type="text", text=f"Navigation refused: {args.get('url')} is not an approved course site")])
    return await handler(request.override(args=args))


# ---- Output shape: one record per course (course fields + evidence) ----

class Session(BaseModel):
    weekday: Literal["MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN"]
    start: str = Field(description="HH:MM")
    end: str | None = Field(description="HH:MM, or null if the page shows only the start time")


class Run(BaseModel):
    """One group of the course: its own start and (if the page says so) end date.
    A flat list of start dates could not say which end date belongs to which start."""
    start: str = Field(description="YYYY-MM-DD")
    end: str | None = Field(description="YYYY-MM-DD if the page states the end date, else null")


class Evidence(BaseModel):
    price: str | None = Field(description="Exact short quote from the page with the price, or null")
    dates: str | None = Field(description="Exact short quote with the start/end dates, or null")


class CourseRecord(BaseModel):
    school: str
    course_name: str
    source_url: str
    price_uah: int | None = Field(description="Total price of the whole course in UAH, or null")
    price_is_minimum: bool = Field(description="true if the page says 'from ...' (від ...)")
    extra_costs_note: str | None = Field(description="Extra costs, or a per-month/per-lesson price")
    runs: list[Run] = Field(description="One entry per start date; empty list if no dates are stated")
    duration_weeks: float | None = Field(description="If a range is given, the longer duration")
    sessions: list[Session] = Field(description="Weekly schedule if stated, else empty list")
    weekly_hours: float | None
    format: Literal["online", "offline", "mixed", "unknown"]
    min_level: Literal["B1", "B2", "C1"] | None
    ielts_module: Literal["academic", "general", "both", "unknown"]
    skill_focus: Literal["all_skills", "reading", "writing", "listening", "speaking", "unknown"]
    evidence: Evidence


class PageCourses(BaseModel):
    courses: list[CourseRecord]


SYSTEM_PROMPT = """You read ONE IELTS course page and extract facts. Today is {today}. Rules:
- First call browser_navigate with the given URL, then browser_snapshot.
- Only read. Never log in, fill forms, enter personal data, register, book or pay.
- Extract only courses the page presents as IELTS preparation. General English, grammar or
  conversation classes are NOT IELTS courses. If the page has none, return an empty list.
- Make one record per course card or group that has its own name, price, start date or schedule.
  Pages often repeat the same card (sliders): skip only exact duplicates (same name and date).
- Use null (or an empty list) for any fact the page does not state. Never invent prices or dates.
- price_uah is the total price of the whole course. If only a per-month or per-lesson price
  is shown, set price_uah to null and write that price in extra_costs_note.
- If an old and a discounted price are both shown, use the current (discounted) price and write
  the old price in extra_costs_note. "від 7500 грн" -> price_is_minimum = true.
- duration_weeks: convert months to weeks ("lasts 3 mths" or "3 місяці" -> 13; 1 month = 4.33 weeks).
  If a range is given ("2 або 3 місяці"), use the LONGER one (safer for the exam deadline).
- Dates: 23.11.26 means 2026-11-23. A date without a year is its next occurrence on or after
  today. Example: if today is 2026-11-27, "5 січня" means 2027-01-05 (not 2026-01-05).
- Courses with a different price or length are DIFFERENT records (e.g. an 18-hour course for
  7 920 грн and a 30-hour course for 13 200 грн are two records, each with its own runs).
- runs: one entry per group start date of THIS course. Set end only if the page states it, e.g.
  "5 січня - 12 лютого" -> start 2027-01-05, end 2027-02-12 (an end is never before its start).
  Do not calculate an end from the duration; leave it null.
- In evidence, copy the exact short text from the page that shows the price and the dates."""


def print_trace(messages) -> None:
    """Show which tools the agent called and how big/failed each result was."""
    for msg in messages:
        for call in getattr(msg, "tool_calls", None) or []:
            print(f"   -> {call['name']}({json.dumps(call['args'], ensure_ascii=False)})")
        if msg.type == "tool":
            if msg.status == "error":  # show why a tool failed (the model sees this text and can retry)
                print(f"   <- {msg.name}: ERROR {error_summary(tool_text(msg))}")
            else:
                print(f"   <- {msg.name}: ok, {len(tool_text(msg)):,} chars")


def error_summary(text: str) -> str:
    """'Error executing tool X: {"ok": false, "error": {"code": C, "message": M}}' -> 'C: M'."""
    try:
        error = json.loads(text[text.index("{"):])["error"]
        return f"{error['code']}: {error['message']}"
    except (ValueError, KeyError, TypeError):  # not our JSON (e.g. a schema error): first 300 characters
        return " ".join(text.split())[:300]


def tool_text(msg) -> str:
    """Text of a tool result message (the adapter gives a string or a list of text blocks)."""
    if isinstance(msg.content, str):
        return msg.content
    return "\n".join(b.get("text", "") for b in msg.content if isinstance(b, dict))


def page_problem(messages) -> str | None:
    """Decide in CODE whether the page was really read. Without this, a blocked or missing page
    gave "0 courses", the same as a page with no IELTS courses (failure looked like empty)."""
    navs = [m for m in messages if m.type == "tool" and m.name == "browser_navigate"]
    if not navs:
        return "the agent never opened the page"
    last = tool_text(navs[-1])
    if navs[-1].status == "error":
        err = re.search(r"net::\w+", last)
        return f"navigation failed: {err.group() if err else last.strip()[:150]}"
    http = re.search(r"HTTP status: (\d+)", last)  # a 404 page is NOT a tool error, so we check it
    if http and int(http.group(1)) >= 400:
        return f"page returned HTTP {http.group(1)}"
    return None


# Month stems as they appear on the pages ("cічня" on British Council is written with a Latin "c").
MONTH_STEMS = ["[сc]іч", "лют", "берез", "квіт", "трав", "черв", "лип", "серп", "верес", "жовт", "листопад", "груд"]


def date_on_page(iso: str, page: str) -> bool:
    """Is this date written on the page as "16.12", "07.12", "23.11.26" or "16 грудня"?"""
    day, month = int(iso[8:10]), int(iso[5:7])
    return bool(re.search(rf"\b0?{day}\.0?{month}\b|\b{day}\s+{MONTH_STEMS[month - 1]}", page))


def check_against_page(course: dict, page: str) -> list[str]:
    """The schema checks the SHAPE, not the truth: the model once wrote min_level "B1" although the
    page shows no level. So every price, level and start/end date must really appear on the page
    text; a value that does not is removed (set to null) and a warning is returned."""
    warnings = []
    if course["price_uah"] is not None:
        # 15500 may be written "15500", "15 500" or with a non-breaking space
        pattern = f"{course['price_uah']:,}".replace(",", r"[\s  ]?")
        if not re.search(rf"\b{pattern}\b", page):
            warnings.append(f"price {course['price_uah']} not found on the page -> removed")
            course["price_uah"] = None
    if course["min_level"] and not re.search(rf"\b{course['min_level']}\b", page):
        warnings.append(f"level {course['min_level']} not found on the page -> removed")
        course["min_level"] = None
    kept = []
    for run in course["runs"]:
        if not date_on_page(run["start"], page):
            warnings.append(f"start date {run['start']} not found on the page -> group removed")
            continue
        if run["end"] and (not date_on_page(run["end"], page) or run["end"] < run["start"]):
            warnings.append(f"end date {run['end']} not found on the page (or before the start) -> removed")
            run["end"] = None
        kept.append(run)
    course["runs"] = kept
    return warnings


def flag_shared_runs(courses: list[dict]) -> None:
    """The same group (same start AND end date) in TWO course records of one page is suspicious: in a live
    test the model put the 30-hour course's group into the 18-hour record (23 lessons instead of 12).
    The records are kept, but both get a warning that is passed on to match_courses and the answer."""
    for i, a in enumerate(courses):
        for b in courses[i + 1:]:
            for run in (r for r in a["runs"] if r in b["runs"]):
                for mine, other in ((a, b), (b, a)):
                    mine["warnings"].append(f"the group starting {run['start']} also appears in the record "
                                            f"'{other['course_name']}' ({other['price_uah']} UAH) - check on the "
                                            "page which course it belongs to")


def save_agent_snapshot(school: str, messages) -> str:
    """Keep the exact page text the model read, so a record can be checked by hand against it."""
    snaps = [tool_text(m) for m in messages if m.type == "tool" and m.name == "browser_snapshot"]
    page = max(snaps, key=len, default="")
    folder = SRC / "scratch" / "agent_snapshots"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{school}.md").write_text(page, encoding="utf-8")
    return page


def root_cause(error: BaseException) -> str:
    """Start-up errors come wrapped in ExceptionGroups ("unhandled errors in a TaskGroup"); unwrap."""
    while isinstance(error, BaseExceptionGroup):
        error = error.exceptions[0]
    return f"{type(error).__name__}: {error}"


def make_model(parallel_tool_calls: bool = True) -> ChatOpenAI:
    """The LLM for all agents (model name and key come from src/.env).
    parallel_tool_calls=False makes the model wait for one tool's result before the next call."""
    load_dotenv(SRC / ".env")
    return ChatOpenAI(
        model=os.environ["OPENROUTER_MODEL"],
        api_key=os.environ["OPENROUTER_API_KEY"],
        base_url="https://openrouter.ai/api/v1",  # OpenRouter speaks the OpenAI API format
        model_kwargs={} if parallel_tool_calls else {"parallel_tool_calls": False},
    )


PLAYWRIGHT_CONNECTION = {"transport": "stdio", "command": PLAYWRIGHT_COMMAND, "args": PLAYWRIGHT_ARGS}


async def read_courses(pages: dict[str, str]) -> dict:
    """Read every page (one agent run per page).
    Returns {"courses": [...], "failed_pages": [{school, url, reason}], "partial": bool}."""
    model = make_model()
    client = MultiServerMCPClient({"playwright": PLAYWRIGHT_CONNECTION})
    courses, failed, done, started = [], [], set(), False

    try:
        # One session for the whole run: otherwise every tool call would start a new, empty browser.
        async with client.session("playwright") as session:
            all_tools = await load_mcp_tools(session, tool_interceptors=[guard_tool_call])
            started = True
            tools = [limit_tool(t) for t in all_tools if t.name in ALLOWED_ARGS]
            print(f"Playwright MCP: discovered {len(all_tools)} tools, agent gets {[t.name for t in tools]}")
            # ProviderStrategy = strict JSON schema enforced by the API: no required field can be skipped.
            # The model doesn't know today's date; without it, "5 січня" became a date in the past.
            prompt = SYSTEM_PROMPT.format(today=date.today().isoformat())
            agent = create_agent(model, tools, system_prompt=prompt,
                                 response_format=ProviderStrategy(PageCourses, strict=True))

            for school, url in pages.items():
                print(f"\n[{school}] {url}")
                try:
                    # One run per page keeps each conversation small (one page snapshot at a time).
                    result = await agent.ainvoke({"messages": [("user", f"School: {school}\nURL: {url}")]})
                except Exception as error:  # e.g. OpenRouter connection lost: lose this page only
                    failed.append({"school": school, "url": url, "reason": root_cause(error)})
                    done.add(school)
                    print(f"   x FAILED: {root_cause(error)}")
                    continue
                print_trace(result["messages"])
                problem = page_problem(result["messages"])
                if problem:
                    failed.append({"school": school, "url": url, "reason": problem})
                    done.add(school)
                    print(f"   x FAILED: {problem}")
                    continue
                page = save_agent_snapshot(school, result["messages"])
                found = [c.model_dump() for c in result["structured_response"].courses]
                if "IELTS" not in page.upper():
                    # The model once called teacher-training courses "IELTS courses" on a page that
                    # never mentions IELTS. A page without the word IELTS has no IELTS courses.
                    found = []
                if not found:
                    # An approved course page with no courses usually means the list did not load
                    # (LSE's Ukrainian page) - report it, don't return a silent empty result.
                    reason = "no IELTS courses found on the page (the course list may not have loaded)"
                    failed.append({"school": school, "url": url, "reason": reason})
                    done.add(school)
                    print(f"   x FAILED: {reason}")
                    continue
                for course in found:
                    course["warnings"] = check_against_page(course, page)
                    if course["ielts_module"] == "unknown":
                        # Our rule: a page that does not say Academic/General is treated as both,
                        # but the student must confirm it with the school.
                        course["ielts_module"] = "both"
                        course["warnings"].append("module (Academic/General) not stated on the page; treated "
                                                  "as both - ask the school's administrators whether the course "
                                                  "fits IELTS Academic")
                flag_shared_runs(found)
                for course in found:
                    for w in course["warnings"]:
                        print(f"   ! {course['course_name']}: {w}")
                print(f"   = {len(found)} course record(s)")
                courses += found
                done.add(school)
    except Exception as error:
        # Before start-up: Playwright never ran. After: the connection broke in the middle
        # (we saw anyio.BrokenResourceError). Either way, report the pages we could not read.
        state = "lost during the run" if started else "did not start"
        reason = f"course search unavailable, Playwright MCP {state} ({root_cause(error)})"
        print(f"x {reason}")
        failed += [{"school": s, "url": u, "reason": reason} for s, u in pages.items() if s not in done]

    return {"courses": courses, "failed_pages": failed, "partial": bool(failed)}


if __name__ == "__main__":
    sys.stdout.reconfigure(errors="replace")  # Windows console (cp1251) cannot print "₴"
    parser = argparse.ArgumentParser(description="Read IELTS course pages with Playwright MCP.")
    parser.add_argument("--pages", nargs="+", metavar="URL", help="pages to read (default: the 4 approved)")
    args = parser.parse_args()
    names = {url: school for school, url in APPROVED_COURSE_PAGES.items()}
    pages = {names.get(u, u.split("/")[2]): u for u in args.pages} if args.pages else APPROVED_COURSE_PAGES

    result = asyncio.run(read_courses(pages))
    out = SRC / "scratch" / "courses.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\n{len(result['courses'])} course records, {len(result['failed_pages'])} failed page(s), "
          f"partial={result['partial']} -> {out.relative_to(SRC)}")
