# IELTS Reading Coach — an agent with two MCP connections

An agent that helps you prepare for **IELTS Academic Reading**. It gives you practice tests from an open
dataset, marks them IELTS-style with explanations, analyses mistakes by question type, estimates your band
and readiness, searches approved school websites **only when a course is needed**, and builds a dated study
plan in the free time of your calendar.

```
                 ┌──────────────── agent/main.py (LangChain agents, OpenRouter LLM) ────────────────┐
 your input    → │ phase 1: coach agent → [code gate on next_action] → course reader → phase 2: planner │ → answer
                 └───────┬──────────────────────────────────┬───────────────────────────┬──────────┘
          streamable HTTP│                             stdio│                           │HTTP
                         ▼                                  ▼                           ▼
     custom MCP server (server/, separate process)   Playwright MCP 0.0.86       ui/app.py (Streamlit,
     6 tools over data/ + state/                      (Chrome, 4 approved pages)  another MCP client)
```

- **Custom MCP server** (`src/server/`) with six tools: `get_practice_test`, `check_answers`,
  `analyse_mistakes`, `assess_readiness`, `match_courses`, `build_study_plan`. Their descriptions and
  input/output schemas are in [`src/server/main.py`](src/server/main.py).
- **Existing MCP server:** Microsoft Playwright MCP reads the approved course pages (read-only, 3 tools only).

## Prerequisites

| Tool | Version used | Why |
|---|---|---|
| Python | 3.13 | agent, server, UI |
| [uv](https://docs.astral.sh/uv/) | 0.10 | installs the Python packages from `uv.lock` |
| Node.js + npx | 22 | runs Playwright MCP (`npx @playwright/mcp@0.0.86`, downloaded on first use) |
| Google Chrome | any recent | the browser Playwright drives (visible window: British Council blocks headless browsers) |
| OpenRouter API key | — | the LLM (`openai/gpt-5.4-mini` by default) |

## Install and configure

```powershell
cd src
uv sync                                   # creates .venv from pyproject.toml + uv.lock
copy .env.example .env                    # on macOS/Linux: cp .env.example .env
```

Open `src/.env` and paste your key after `OPENROUTER_API_KEY=`. The file is ignored by git.
`OPENROUTER_MODEL` selects the model.

Optional environment variables:

| Variable | Effect |
|---|---|
| `IELTS_TODAY=2026-11-27` | fixes "today" for the **server** (repeatable runs: dates, retake gaps, readiness) |
| `PLAYWRIGHT_COMMAND` | command that starts Playwright MCP (default `npx`) |
| `IELTS_SERVER_URL` | where the agent finds the custom server (default `http://127.0.0.1:8000/mcp`) |

## Run

Start each in its own terminal, from `src/`.

| What | Command |
|---|---|
| **Custom MCP server** (start first, keep open) | `uv run python -m server.main` |
| **Agent** (full flow) | `uv run python -m agent.main --target 7.5 --exam 2027-03-13 --hours 6 --budget 14000 --weekday 18:00-22:00 --weekend 10:00-20:00` |
| UI (optional) | `uv run streamlit run ui/app.py` → http://localhost:8501 |

Agent options:

- `--answers FILE`: submit answers first (try `demo/diagnostic_answers.json`)
- `--courses`: search courses even if not recommended
- `--course-file FILE`: replay recorded course records instead of using Playwright
- `--max-weekday`, `--max-weekend`: daily hour limits

All facts about you are **required** arguments: the agent never guesses them. The final answer is saved to
`scratch/last_answer.md` and the full trace to `scratch/last_run.log`. To start over with an empty
history, delete `src/state/`.

## Offline course data

The custom server needs **no network** at runtime (local dataset, band table, calendar).
`demo/courses.json` is a recorded output of the course reader (4 pages, 2026-11-27), so
`--course-file demo/courses.json` runs the flow without Playwright. Course details may be out of date.
To run only the Playwright course reader: `uv run python -m agent.course_reader`.

## Folders (inside `src/`)

| Path | Content |
|---|---|
| `agent/` | `main.py` (the agent flow), `course_reader.py` (Playwright sub-agent) |
| `server/` | MCP server: `main.py` (tool contracts) + logic modules |
| `ui/` | Streamlit UI (MCP client) |
| `tools/` | `prepare_dataset.py`, which rebuilds the practice test bank from Hugging Face |
| `data/` | practice test bank, band table, sample calendar |
| `demo/` | sample answer files, recorded course records, calendar template |
| `state/`, `scratch/` | runtime files (history, plan, page copies), ignored by git |

The [`agent-sessions/`](agent-sessions/) folder holds the logs of the AI-agent sessions used to build this project.

## Data and limitations

- Reading tests: [irfanhossainsust/ielts-style-reading-passage3](https://huggingface.co/datasets/irfanhossainsust/ielts-style-reading-passage3)
  (MIT). They are **AI-generated** Passage-3-style tests, not real IELTS papers.
- Band table: an indicative Academic Reading conversion prepared by hand, so all bands are **estimates**.
- Calendars contain synthetic events only.
- This project is not affiliated with or endorsed by IELTS or the course providers it reads.
