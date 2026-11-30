"""Streamlit UI for the IELTS Coach MCP server. It is just another MCP client (like the agent):
every button calls a server tool over HTTP, the UI has no IELTS logic of its own.

1) start the server:   uv run python -m server.main
2) start the UI:       uv run streamlit run ui/app.py      (from src/, opens http://localhost:8501)
"""

import asyncio
import json
from datetime import date, time, timedelta
from pathlib import Path

import pandas as pd  # installed together with streamlit
import streamlit as st
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

URL = "http://127.0.0.1:8000/mcp"
SRC = Path(__file__).resolve().parent.parent
DEMO_DIR = SRC / "demo"  # prepared answer files (*answers*.json) and recorded course records
COURSE_FILES = {"Recorded course records (demo/courses.json)": SRC / "demo" / "courses.json",
                "Latest Playwright run (scratch/courses.json)": SRC / "scratch" / "courses.json"}
TYPES = ["yes_no_not_given", "true_false_not_given", "multiple_choice", "matching_features",
         "matching_sentence_endings", "summary_completion", "sentence_completion"]
FIXED_CHOICES = {"yes_no_not_given": ["YES", "NO", "NOT GIVEN"],
                 "true_false_not_given": ["TRUE", "FALSE", "NOT GIVEN"]}
TREND_ICON = {"improving": "📈 improving", "worse": "📉 worse", "stuck": "➖ stuck", "insufficient_data": "… too few"}


# ---------- talking to the MCP server ----------

async def _mcp(name: str | None, args: dict):
    async with streamablehttp_client(URL) as (read, write, _), ClientSession(read, write) as session:
        await session.initialize()
        if name is None:
            return [tool.name for tool in (await session.list_tools()).tools]
        return await session.call_tool(name, args)


def root_cause(error: BaseException) -> str:
    while isinstance(error, BaseExceptionGroup):
        error = error.exceptions[0]
    return f"{type(error).__name__}: {error}"


def call_tool(name: str, args: dict) -> dict | None:
    """Structured result on success. On failure: show the error code + message, return None."""
    try:
        result = asyncio.run(_mcp(name, args))
    except Exception as error:
        st.error(f"Cannot reach the MCP server at {URL}. Start it: `uv run python -m server.main`\n\n"
                 f"({root_cause(error)})")
        return None
    if result.isError:
        text = "\n".join(block.text for block in result.content if block.type == "text")
        try:  # our server's errors: "Error executing tool X: {json}"
            error = json.loads(text[text.index("{"):])["error"]
            st.error(f"**{error['code']}**: {error['message']}")
            if error["details"]:
                st.json(error["details"], expanded=False)
        except ValueError:  # schema errors from the SDK are plain text
            st.error(text)
        return None
    return result.structuredContent


# ---------- callbacks (run before the page is redrawn) ----------

def load_answers(file_name: str) -> None:
    data = json.loads((DEMO_DIR / file_name).read_text(encoding="utf-8"))
    st.session_state.prefill = data["answers"]
    st.session_state.prefill_test = data["test_id"]
    st.session_state.form_version += 1  # new widget keys -> the form shows the loaded answers


def practise_weakest(types: list[str]) -> None:
    st.session_state.mode = "Focus on question types"
    st.session_state.focus = types


# ---------- page ----------

st.set_page_config(page_title="IELTS Reading Coach", page_icon="📘", layout="wide")
st.session_state.setdefault("form_version", 0)
st.title("📘 IELTS Reading Coach")

with st.sidebar:
    st.header("MCP server")
    st.caption(URL)
    try:
        tools = asyncio.run(_mcp(None, {}))
        st.success(f"Connected: {len(tools)} tools")
        st.write("\n".join(f"- `{t}`" for t in tools))
    except Exception as error:
        st.error(f"Not reachable. Start it with `uv run python -m server.main`\n\n{root_cause(error)}")

practice_tab, progress_tab, plan_tab = st.tabs(["📝 Practice", "📊 Progress", "🎯 Plan"])

with practice_tab:
    mode = st.radio("Which test?", ["Diagnostic test", "Focus on question types", "Next new test"],
                    horizontal=True, key="mode")
    args = {"diagnostic": True} if mode == "Diagnostic test" else {}
    if mode == "Focus on question types":
        args["focus_question_types"] = st.multiselect("Focus types (max 3)", TYPES, max_selections=3, key="focus")
    if mode != "Diagnostic test" and st.checkbox("Allow retakes of tests I already did (counted 14+ days later)"):
        args["exclude_completed"] = False
    if st.button("Get test", type="primary"):
        test = call_tool("get_practice_test", args)
        if test:
            st.session_state.update(test=test, result=None, prefill={}, prefill_test=None)
            st.session_state.form_version += 1

    test = st.session_state.get("test")
    if test:
        st.subheader(test["title"])
        st.caption(f"{test['subtitle']}  \nTest `{test['test_id']}` · {test['selection_reason']}")
        with st.expander("📄 Passage", expanded=True):
            for p in test["paragraphs"]:
                st.markdown(f"**{p['label']}** {p['text']}")

        files = sorted(f.name for f in DEMO_DIR.glob("*answers*.json"))
        col1, col2 = st.columns([3, 1])
        chosen = col1.selectbox("Prepared answer file", files, label_visibility="collapsed")
        col2.button("Fill answers from file", on_click=load_answers, args=(chosen,), disabled=not files)
        prefill = st.session_state.get("prefill", {})
        if prefill and st.session_state.get("prefill_test") != test["test_id"]:
            st.warning(f"That file is for test {st.session_state.prefill_test}, not {test['test_id']}.")

        version = st.session_state.form_version
        with st.form("answers"):
            for group in test["question_groups"]:
                st.markdown(f"#### {group['instructions']}")
                if group["summary_text"]:
                    st.info(group["summary_text"])
                if group["options"]:
                    st.markdown("\n".join(f"- **{o['label']}** {o['text']}" for o in group["options"]))
                for q in group["questions"]:
                    key, label, value = f"q{q['number']}_{version}", f"**{q['number']}.** {q['question']}", \
                        prefill.get(str(q["number"]))
                    if group["type"] in FIXED_CHOICES or q["options"] or group["options"]:
                        choices = (FIXED_CHOICES.get(group["type"]) or [o["label"] for o in q["options"]]
                                   or [o["label"] for o in group["options"]])
                        texts = {o["label"]: o["text"] for o in q["options"]}
                        st.radio(label, choices, key=key, horizontal=not texts,
                                 index=choices.index(value) if value in choices else None,
                                 format_func=lambda c, texts=texts: f"{c}. {texts[c]}" if c in texts else c)
                    else:  # sentence completion: words from the passage
                        st.text_input(label, value=value or "", key=key, max_chars=100)
            submitted = st.form_submit_button("Check answers", type="primary")

        if submitted:
            answers = {str(q["number"]): st.session_state[f"q{q['number']}_{version}"] or ""
                       for g in test["question_groups"] for q in g["questions"]}
            st.session_state.result = call_tool("check_answers", {"test_id": test["test_id"], "answers": answers})

        result = st.session_state.get("result")
        if result:
            st.success(f"Saved as attempt `{result['attempt_id']}`")
            if result["retake_of"]:
                st.info(f"Retake of `{result['retake_of']}`: your improvement on this test counts half in Progress.")
            c1, c2, c3 = st.columns(3)
            c1.metric("Score", f"{result['correct_count']} / {result['total']}")
            c2.metric("Percent", f"{result['score_percent']}%")
            c3.metric("Mistakes", result["total"] - result["correct_count"])
            st.dataframe(pd.DataFrame([{
                "Q": r["number"], "type": r["question_type"], "your answer": r["your_answer"],
                "correct": r["correct_answer"], "": "✅" if r["correct"] else "❌"} for r in result["results"]]),
                hide_index=True, width="stretch")
            for r in result["results"]:
                if not r["correct"]:
                    with st.expander(f"❌ Q{r['number']} · {r['question_type']}: "
                                     f"'{r['your_answer']}' → '{r['correct_answer']}'"):
                        if r["note"]:
                            st.warning(r["note"])
                        st.write(r["explanation"])
                        st.caption(f"Evidence: {r['evidence']}")

with progress_tab:
    last_n = st.slider("Attempts to analyse", 2, 20, 5)
    if st.button("Analyse my mistakes", type="primary"):
        st.session_state.analysis = call_tool("analyse_mistakes", {"last_n_attempts": last_n})
    analysis = st.session_state.get("analysis")
    if analysis:
        st.caption(f"{analysis['attempts_analysed']} attempts analysed "
                   f"({analysis['retakes_in_analysis']} retakes, their improvement counted half)")
        st.markdown("**Accuracy per attempt (%)** - each line is a question type")
        st.line_chart(pd.DataFrame({r["question_type"]: pd.Series(r["accuracy_history"], index=range(
            1, len(r["accuracy_history"]) + 1)) for r in analysis["by_type"]}), y_label="%", x_label="attempt")
        st.dataframe(pd.DataFrame([{"type": r["question_type"], "weakness score": r["weakness_score"],
                                    "mistakes (all tests)":
                                        f"{r['mistakes_all_attempts']} of {r['answered_all_attempts']}",
                                    "accuracy %": r["accuracy"], "answered": r["answered"],
                                    "trend": TREND_ICON[r["trend"]]}
                                   for r in analysis["by_type"]]), hide_index=True, width="stretch")
        if analysis["weakest_types"]:
            st.markdown("**Weakest types** (highest weakness score in all your tests): "
                        + ", ".join(f"`{t}`" for t in analysis["weakest_types"]))
            st.button("Practise my weakest types", on_click=practise_weakest, args=(analysis["weakest_types"],),
                      help="Then open the Practice tab and press 'Get test'")
        for e in analysis["example_mistakes"]:
            with st.expander(f"Example · {e['question_type']}: '{e['your_answer']}' → '{e['correct_answer']}' "
                             f"(test {e['test_id']}, Q{e['number']})"):
                st.write(e["explanation"])

with plan_tab:
    st.markdown("#### 1. Readiness: estimated band and verdict")
    c1, c2, c3, c4 = st.columns(4)
    target = c1.selectbox("Target Reading band", [b / 2 for b in range(8, 19)], index=7)  # 7.5
    exam = c2.date_input("Exam date", value=date(2027, 3, 13))
    hours = c3.number_input("Hours per week you can study", 1.0, 40.0, 6.0, 0.5)
    budget = c4.number_input("Course budget, UAH", 1, 200_000, 14_000, 500)
    if st.button("Assess readiness", type="primary"):
        st.session_state.update(readiness=call_tool("assess_readiness", {
            "target_band": target, "exam_date": exam.isoformat(), "weekly_hours": hours}), match=None, plan=None)
    ready = st.session_state.get("readiness")
    if ready:
        m1, m2, m3, m4 = st.columns(4)
        m1.metric("Estimated band", ready["current_band"])
        m2.metric("Gap to target", ready["gap"])
        m3.metric("Needed pace", f"{ready['required_pace']} / month")
        m4.metric("Recommended hours", f"{ready['recommended_weekly_hours']} h/week")
        verdict = ready["verdict"].replace("_", " ") + (" + extra hours" if ready["extra_hours_needed"] else "")
        (st.warning if ready["verdict"] == "course_recommended" else st.success)(f"**Verdict: {verdict}**  \n{ready['reason']}")
        st.caption(("Preliminary: based on fewer than 3 tests. " if ready["preliminary"] else "")
                   + "Bands are estimates (Passage 3 tests only)."
                   + (f" Assess again on {ready['reassess_date']}." if ready["reassess_date"] else ""))

    st.markdown("#### Your calendar")
    uploaded = st.file_uploader("Upload your calendar (.ics, e.g. a Google Calendar export) - optional", type=["ics"])
    calendar_ics = uploaded.getvalue().decode("utf-8") if uploaded else None  # sent as text to the server
    st.caption("Google Calendar: Settings → Import & export → Export (a .zip with .ics files). Template with "
               "synthetic events: `src/demo/calendar_template.ics`. Without an upload the server's demo calendar "
               "`data/calendar.ics` is used.")

    st.markdown("#### 2. Courses")
    if ready and ready["next_action"] == "search_courses":
        files = {label: path for label, path in COURSE_FILES.items() if path.exists()}
        source = st.radio("Course records read by Playwright", list(files), horizontal=True)
        st.caption("Read the school pages again: `uv run python -m agent.course_reader` -> scratch/courses.json")
        buffer = st.number_input("The course must end this many days before the exam", 0, 60, 7)
        if st.button("Match courses", type="primary"):
            records = json.loads(files[source].read_text(encoding="utf-8"))["courses"]
            st.session_state.update(match=call_tool("match_courses", {
                "courses": records, "budget_uah": budget, "exam_date": exam.isoformat(), "buffer_days": buffer,
                "calendar_ics": calendar_ics}), plan=None)
        match = st.session_state.get("match")
        if match:
            (st.success if match["best"] else st.error)(match["advice"])
            st.dataframe(pd.DataFrame([{
                "school": f["school"], "course": f["course_name"], "start": f["start"],
                "end": f["end"] + (" (est.)" if f["end_is_estimated"] else ""), "UAH": f["price_uah"],
                "clashes": f"{f['lessons_clashing']} of {f['lessons_total']}", "warnings": "; ".join(f["warnings"]),
                "price on page": (f["evidence"] or {}).get("price")} for f in match["fitting"]]),
                hide_index=True, width="stretch")
            with st.expander(f"Rejected ({len(match['rejected'])}) and incomplete ({len(match['incomplete'])})"):
                for x in match["rejected"]:
                    st.write(f"❌ {x['school']} · {x['course_name']} {x['start'] or ''}: {'; '.join(x['reasons'])}")
                for x in match["incomplete"]:
                    st.write(f"❔ {x['school']} · {x['course_name']} {x.get('start') or ''}: missing {', '.join(x['missing'])}")
    elif ready:
        st.info("Take one more test (Practice tab) to confirm the course verdict before searching for courses."
                if ready["next_action"] == "take_another_test" else
                "Self-study is enough for now, so no course search is needed (Playwright is not used).")

    st.markdown("#### 3. Study plan")
    if ready:
        best = (st.session_state.get("match") or {}).get("best")
        st.caption("When can you study? Set both windows (no preset: only you know your days).")
        c1, c2, c3, c4 = st.columns(4)
        windows = [c1.time_input("Weekdays from", None), c2.time_input("Weekdays until", None),
                   c3.time_input("Weekends from", None), c4.time_input("Weekends until", None)]
        c1, c2, c3, c4 = st.columns(4)
        max_wd = c1.number_input("Max study h per weekday", 0.5, 8.0, 4.0, 0.5, help="Lessons included; keep time for sleep and rest")
        max_we = c2.number_input("Max study h per weekend day", 0.5, 8.0, 6.0, 0.5)
        minutes = c3.number_input("Session minutes", 30, 120, 60, 15)
        plan_hours = c4.number_input("Self-study h/week", 1.0, 40.0, float(ready["recommended_weekly_hours"]), 0.5)
        focus = st.multiselect("Focus types (weakest first)", TYPES, default=ready["focus_question_types"], max_selections=3)
        use_course = st.checkbox(f"Include the course: {best['school']} · {best['course_name']} from {best['start']}"
                                 if best else "Include a course (none chosen)", value=bool(best), disabled=not best)
        if st.button("Build study plan", type="primary", disabled=not focus or None in windows):
            st.session_state.plan = call_tool("build_study_plan", {
                "exam_date": exam.isoformat(), "weekly_hours": plan_hours, "focus_question_types": focus,
                "weekday_from": windows[0].strftime("%H:%M"), "weekday_to": windows[1].strftime("%H:%M"),
                "weekend_from": windows[2].strftime("%H:%M"), "weekend_to": windows[3].strftime("%H:%M"),
                "max_hours_weekday": max_wd, "max_hours_weekend": max_we, "session_minutes": minutes,
                "course": best if use_course else None, "current_band": ready["current_band"],
                "target_band": ready["target_band"], "calendar_ics": calendar_ics})
        plan = st.session_state.get("plan")
        if plan:
            f = plan["feasibility"]
            if f["enough_time"]:
                st.success(f"✅ {f['advice']} ({f['planned_hours']} of {f['needed_hours']} h)")
            else:
                st.error(f"⏳ {f['advice']}")
                o1, o2, o3 = st.columns(3)
                o1.metric("Hours that fit", f"{f['planned_hours']} of {f['needed_hours']} h", f"{f['share_percent']}%",
                          delta_color="off")
                if f["lower_target_band"] is not None:
                    o2.metric("Option 1: reachable target", f["lower_target_band"])
                o3.metric("Option 2: exam not before", f["later_exam_date"])
            t = plan["totals"]
            m1, m2, m3, m4 = st.columns(4)
            m1.metric("Self-study", f"{t['self_study_hours']} h")
            m2.metric("Course + homework", f"{t['course_hours'] + t['homework_hours']} h")
            m3.metric("Mock tests", f"{t['mock_test_hours']} h")
            m4.metric("Weeks", t["weeks"])
            for w in plan["warnings"]:
                st.warning(w)
            sessions = pd.DataFrame(plan["sessions"])
            sessions["hours"] = (pd.to_datetime(sessions["end"], format="%H:%M")
                                 - pd.to_datetime(sessions["start"], format="%H:%M")).dt.seconds / 3600
            sessions["week"] = [str(date.fromisoformat(d) - timedelta(days=date.fromisoformat(d).weekday()))
                                for d in sessions["date"]]
            st.markdown("**Hours per week**")
            st.bar_chart(sessions.pivot_table(index="week", columns="kind", values="hours", aggfunc="sum").fillna(0))
            sessions["day"] = [date.fromisoformat(d).strftime("%a") for d in sessions["date"]]
            st.dataframe(sessions[["date", "day", "start", "end", "kind", "focus", "activity"]],
                         hide_index=True, width="stretch")
