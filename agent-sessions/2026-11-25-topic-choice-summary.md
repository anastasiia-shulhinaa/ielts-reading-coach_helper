# Session summary — 2026-11-25 · topic-choice

_Edited for publication: some wording and names were changed, and some sections were removed._

**Author:** repository owner · **Agent:** Claude (claude.ai web chat) · **Duration:** ~150 min

## Goal

Understand the MCP project brief in plain words and choose a project topic where both MCP
servers (one existing, one custom) are actually needed.

## What the agent did

- Explained the brief: one existing MCP server from the approved list (Obsidian, Playwright,
  Weather), one custom server with at least 3 "smart" tools, and tools chained so that one result
  changes the next step.
- Proposed topics over several rounds (bag price finder, IELTS coach, trip planners, book
  recommender, nutrition coach, budget planner, outfit planner, cooking timeline, and others) and
  checked them against the project rules (approved servers, data without logins, at most one
  search-type tool).
- Checked three Hugging Face IELTS datasets and six Ukrainian IELTS course pages for usable data.
- Produced files: a Playwright check script (`check_bc_history.py`, never run, not used), a project
  doc (outdated, still describes the Obsidian version), a tool-contract template, an approval email
  draft, and two condensed session logs (not used; the raw log is the PDF conversion).

**Final topic:** IELTS Academic coach agent. Custom server with 6 tools (`get_practice_test`,
`check_answers`, `analyse_mistakes`, `assess_readiness`, `match_courses`, `build_study_plan`).
Playwright reads approved course pages only when `assess_readiness` says a course is needed.
Data: IELTS-style Reading Passage 3 dataset (MIT), Academic band table, exported `.ics` calendar.

## What landed in src/

- `src/design/TOPIC.md`: final topic description
- `src/design/CONTRACTS.md`: draft tool-contract template (v0.1, before code)
- No code yet. Not committed yet.

## Dead ends / friction

At first, the AI proposed topics and existing MCP tools too straightforwardly, mainly to meet the brief requirements. It selected MCPs from the available list without really considering whether they were logically necessary or suitable for the specific project.
I also felt that some of the proposed tools did not fit my vision. Their responsibilities overlapped, even though they had different names or actions, such as reading and writing. The AI did not immediately recognize that some tools were quite similar and essentially served the same purpose.
Overall, the suggestions seemed more focused on including the required components than on building a logical solution where each tool and MCP had a clear reason to be included.

## Lesson

I learned that meeting the technical requirements is not enough. The tools and MCPs should be selected based on the actual needs of the project, not just because they are available or required by the brief. To my mind, it is better to come up with the initial idea myself and use AI mainly to identify potential problems, find weaknesses and check whether the proposed solution makes sense.
I also understood that I need to question AI suggestions and check whether each component has a clear purpose. AI can help me evaluate and improve my ideas, but I should not assume that its proposed architecture is logical or that all suggested integrations are necessary.

## Next

- Request approval for using the course pages and Google Calendar MCP, if needed.

- Start building version 1 of the custom server, implementing and testing one tool at a time.

- Keep CONTRACTS.md updated according to the actual implementation.

- Update or remove the outdated project documentation.

Summary: agent-drafted, author-edited
