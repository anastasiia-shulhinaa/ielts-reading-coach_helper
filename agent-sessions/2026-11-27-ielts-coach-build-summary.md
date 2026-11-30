# Session summary — 2026-11-27 · ielts-coach-build

_Edited for publication: some wording and names were changed, and some sections were removed._

**Author:** repository owner · **Agent:** Claude Code (Opus 5.5; Sonnet 5.5 from the tool-calling evaluation onwards) · **Duration:** ~8 h (about 15:10–23:50, estimated from file times)

## Goal

Check the IELTS Reading coach topic against the MCP brief, then build it in four parts with a stop for
verification after each: (1) a Playwright course reader, (2) a custom MCP server with practice and analysis
tools, (3) decision and planning tools, (4) the full agent. Then document it for the live demo.

## What the agent did

- Reviewed the topic and the draft `CONTRACTS.md` against `BRIEF.md`: the topic meets the requirements.
  Listed risks (Playwright might never run in the demo; band estimate from Passage-3 tests only; a per-week
  improvement rate cannot work with same-day attempts; one test is too little data) and asked clarifying
  questions. Checked the Hugging Face dataset: MIT, AI-generated, 7 question-type labels.
- Agreed with the author: Reading band only; trend per attempt; verdict from the required pace (gap ÷ months
  left); courses searched only after 2 tests; self-study hours not reduced by a course; weekday/weekend time
  windows and daily limits; "lower target or later exam" when the hours do not fit.
- Part 1: built the Playwright MCP 0.0.86 course reader (3 read-only tools, an interceptor that refuses other
  sites, strict structured output, a fact check against the page text). Ran each failure first and recorded the
  exact error before handling it (British Council refusing headless Chrome, an allow-list hiding Green Forest's
  price, LSE not drawing its list, Playwright not starting).
- Part 2: curated 24 tests and built the custom MCP server (streamable HTTP) with `get_practice_test`,
  `check_answers`, `analyse_mistakes`; retake rule (14 days, improvement counted half), smoothed weakness score;
  a Streamlit UI and a prepared answer file.
- Part 3: `assess_readiness`, `match_courses`, `build_study_plan` with calendar upload, time windows, daily
  limits and a feasibility rule; the diagnostic test can be taken once.
- Part 4: the agent (coach and planner agents, a plain `if` on `next_action` as the Playwright gate, code checks
  that the required tools were really called), short tool results for the model, demo scenarios,
  `tools/check_trace.py`, 7 demo cases with 4 recorded traces.
- Documentation: audited `CONTRACTS.md` against the running server, wrote the design rationale, the requirements
  coverage and the demo checklist; deleted generated files; committed and pushed.

The raw log was exported at 23:51 and ends at the Part 4 push. Before committing, one placeholder proxy URL
(quoted from a false alarm of a credential check) was redacted; the section that held it was later removed.

## What landed in src/

- `server/` (MCP server, 6 tools), `agent/` (`main.py`, `course_reader.py`), `ui/app.py`, `tools/` (dataset
  preparation, manual client, reset, seeding, trace checker, Playwright explorer).
- `data/` (24 tests, band table, demo calendar), `demo/` (answer files, recorded courses, calendar template,
  4 traces), `design/` (contracts, rationale, requirements, demo script, demo cases, topic, course-page
  notes), `README.md`.
- 21 commits on four branches, all pushed: `part-1-playwright` (4), `part-2-server` (5), `part-3-planning` (6),
  `part-4-agent` (6). Parts 1–3 are merged into `main` (PRs #4–#6).

## Dead ends / friction

The first Playwright run looked successful, but the data was wrong. The output said
`error=False`, which read like an error, and when I compared the course records with the live
websites, Green Forest's price was missing and its level was B1 instead of B2. I found the price
myself in the page's HTML with developer tools. The agent then tested the cause: the domain
allow-list we added for safety blocked resources the page needed. LSE showed only one course and
no start dates; the English version of the page worked better, but the exact cause inside the site
was never found, so it is still handled as a possible failed page. British Council refused the
invisible (headless) browser.
Some logic only became correct after I questioned it: the "weakest question type" was biased
towards types that appear more often, and plans could ask for more study hours per day than a
person can realistically do.

## Lesson

A run that reports "ok" is not proof that the result is correct. I have to compare the output
with the real source, and the most useful checks were the ones I did by hand: the live page, the
developer tools, a private browser window. Rules that must always hold (approved pages only, no
invented prices, Playwright only when needed) should be enforced in code, not only asked for in a
prompt. The agent was good at finding a cause once I showed it real evidence, but the domain
decisions — what is fair, what is realistic for a student — had to come from me.

## Next

- Rehearse the live demo once with a timer (`src/design/DEMO_SCRIPT.md`).

Summary: agent-drafted, author-edited
