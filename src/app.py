"""ResearchMate - Streamlit dashboard. Run with:  streamlit run src/app.py"""
from __future__ import annotations

import os
import sys
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import pandas as pd  # noqa: E402
import streamlit as st  # noqa: E402

st.set_page_config(page_title="ResearchMate", page_icon="📚", layout="wide")

# Streamlit Cloud "Secrets" -> environment variables (never committed to the repo)
try:
    for _k in ("GEMINI_API_KEY", "GEMINI_MODEL", "RESEARCHMATE_SOURCE"):
        if _k in st.secrets and not os.environ.get(_k):
            os.environ[_k] = str(st.secrets[_k])
except Exception:
    pass

import deadline_manager as dm  # noqa: E402
from agent import AgentController  # noqa: E402
from config import Settings, load_env  # noqa: E402
from library import Library  # noqa: E402
from logger import AuditLogger  # noqa: E402
from research_tool import CATEGORY_MAP  # noqa: E402

load_env()


@st.cache_resource
def get_services():
    s = Settings()
    s.ensure_dirs()
    return s, AgentController(s), Library(s.db_path), AuditLogger(s.traces_path, s.secrets())


settings, ctl, lib, audit = get_services()

STATUS_COLORS = {"running": "#1f77b4", "COMPLETED": "#2ca02c", "COMPLETED_WITH_WARNINGS": "#e69f00",
                 "STOPPED BY USER": "#d62728", "FAILED": "#d62728", "idle": "#7f7f7f"}

st.title("📚 ResearchMate")
st.caption("Autonomous research management agent - discovers, analyses, organises and monitors papers through real "
           "tools, with guardrails, a kill switch and a full audit trail.")
if settings.gemini_key:
    st.sidebar.success(f"Gemini analysis ON ({settings.gemini_model})")
else:
    st.sidebar.warning("No GEMINI_API_KEY set - using the offline extractive analyser (labelled in every record).")
st.sidebar.markdown(
    f"**Limits per run:** {settings.max_papers} papers, {settings.max_retries} retries, {settings.timeout:.0f}s timeout  \n"
    "**Writes only to:** `data/`, `traces/`, `reports/`  \n**Source:** arXiv (initial supported source)"
)

tab_run, tab_profile, tab_lib, tab_dead, tab_brief, tab_audit = st.tabs(
    ["🤖 Agent", "⚙️ Profile", "📖 Library", "⏰ Deadlines", "📝 Reading Brief", "🔍 Audit Trail"]
)

# ------------------------------------------------------------------------------------------------ Agent
with tab_run:
    profile = lib.get_profile()
    if not profile:
        st.info("Create your research profile in the **Profile** tab first, then come back and run the agent.")
    else:
        st.write(f"**Topic:** {profile['topic']}  |  **Keywords:** {', '.join(profile.get('keywords', [])) or '-'}  |  "
                 f"**Schedule:** {profile.get('frequency', 'Weekly')}")

    options = {"arXiv (live API)": "arxiv", "Mock fixtures (offline demo/test data - labelled [MOCK])": "mock"}
    default_idx = 1 if settings.source == "mock" else 0
    choice = st.radio("Paper source", list(options), index=default_idx, horizontal=True, disabled=ctl.is_running())

    c1, c2, _ = st.columns([1, 1, 4])
    if c1.button("▶ Run agent", type="primary", disabled=ctl.is_running() or not profile, use_container_width=True):
        ctl.start(trigger="manual-ui", source=options[choice])
        st.session_state["was_running"] = True
        st.rerun()
    if c2.button("⛔ Stop Agent", disabled=not ctl.is_running(), use_container_width=True):
        ctl.stop()

    def monitor() -> None:
        snap = ctl.snapshot()
        running = ctl.is_running()
        if not running and st.session_state.get("was_running"):
            st.session_state["was_running"] = False
            st.rerun()
        color = STATUS_COLORS.get(snap["status"], "#7f7f7f")
        label = snap["status"].replace("_", " ")
        st.markdown(f"### Live monitor &nbsp; <span style='background:{color};color:white;padding:2px 10px;"
                    f"border-radius:6px;font-size:0.8em'>{label}</span>", unsafe_allow_html=True)
        if snap["run_id"]:
            st.caption(f"Run `{snap['run_id']}` - trigger: {snap['trigger']}")
        a, b = st.columns(2)
        a.markdown(f"**Task:** {snap['task']}  \n**Stage:** {snap['stage']}")
        b.markdown(f"**Tool in use:** `{snap['tool']}`  \n**Message:** {snap['message'] or '-'}")
        c = snap["counters"]
        cols = st.columns(6)
        for col, (name, key) in zip(cols, [("Retrieved", "retrieved"), ("Duplicates skipped", "duplicates"),
                                           ("Excluded", "irrelevant"), ("Analysed", "analysed"),
                                           ("Saved", "saved"), ("Notes", "notes")]):
            col.metric(name, c[key])
        cols = st.columns(4)
        cols[0].metric("Tool calls", c["tool_calls"])
        cols[1].metric("Flagged (untrusted)", c["flagged"])
        cols[2].metric("Needs review / invalid", c["needs_review"] + c["invalid"])
        u = snap["usage"]
        cost = f"${u['est_cost_usd']:.4f}" if u["est_cost_usd"] is not None else "n/a (set GEMINI_PRICE_* to estimate)"
        cols[3].metric("LLM calls / tokens", f"{u['calls']} / {u['tokens_in'] + u['tokens_out']}")
        st.caption(f"Estimated API cost: {cost}")
        if snap["decisions"]:
            st.markdown("**Agent decisions (newest last)**")
            st.code("\n".join(snap["decisions"][-14:]), language="text")
        if snap["warnings"]:
            with st.expander(f"⚠️ Warnings ({len(snap['warnings'])})"):
                for w in snap["warnings"]:
                    st.write("- " + w)
        if snap["errors"]:
            for e in snap["errors"]:
                st.error(e)
        if snap["status"] == "STOPPED BY USER":
            st.error("STOPPED BY USER - saved records were preserved and the stop was written to the audit log.")
        elif snap["status"] in ("COMPLETED", "COMPLETED_WITH_WARNINGS") and snap["brief_path"]:
            st.success(f"Run finished. Reading brief saved: `{Path(snap['brief_path']).name}`")

    st.fragment(run_every=1 if ctl.is_running() else None)(monitor)()

# ------------------------------------------------------------------------------------------------ Profile
with tab_profile:
    st.subheader("Research profile")
    p = lib.get_profile() or {}
    cats = list(CATEGORY_MAP)
    rels = ["Moderately relevant and above", "Highly relevant only"]
    freqs = ["Weekly", "Daily"]
    with st.form("profile_form"):
        topic = st.text_input("Research topic", p.get("topic", "Optical Fiber Communication"))
        kws = st.text_area("Keywords (comma-separated)", ", ".join(p.get("keywords", ["optical amplifiers", "fiber attenuation", "dispersion"])))
        st.multiselect("Preferred sources", ["arXiv"], default=["arXiv"], disabled=True,
                       help="arXiv is the initial supported source. Other publishers are future work.")
        category = st.selectbox("Research category", cats, index=cats.index(p.get("category", "Any")) if p.get("category", "Any") in cats else 0)
        relevance = st.selectbox("Relevance preference", rels, index=rels.index(p.get("relevance", rels[0])) if p.get("relevance", rels[0]) in rels else 0)
        frequency = st.selectbox("Monitoring frequency", freqs, index=freqs.index(p.get("frequency", "Weekly")) if p.get("frequency", "Weekly") in freqs else 0,
                                 help="Used by `python src/cli.py --only-if-due` (cron / scheduler). The UI runs on demand.")
        if st.form_submit_button("💾 Save profile", type="primary"):
            keywords = [k.strip() for k in kws.split(",") if k.strip()]
            if not topic.strip():
                st.error("Topic is required.")
            else:
                lib.save_profile({"topic": topic.strip(), "keywords": keywords, "category": category,
                                  "relevance": relevance, "frequency": frequency})
                st.success("Profile saved. Go to the Agent tab and press Run.")

# ------------------------------------------------------------------------------------------------ Library
with tab_lib:
    st.subheader("Reference library")
    f1, f2, f3 = st.columns([3, 1, 2])
    q = f1.text_input("Search title / abstract / summary / notes", "")
    yr = f2.text_input("Year", "")
    stt = f3.selectbox("Status", ["", "new", "needs_review", "flagged_injection"], format_func=lambda x: x or "All")
    papers = lib.list_papers(search=q, year=yr, status=stt)
    st.caption(f"{len(papers)} paper(s) shown of {lib.count_papers()} in the library, {lib.count_notes()} notes")
    if papers:
        df = pd.DataFrame(papers)[["id", "title", "authors", "published", "relevance", "status", "source", "has_note"]]
        st.dataframe(df, use_container_width=True, hide_index=True)
        st.download_button("⬇ Export library (CSV)", lib.export_csv(), "researchmate_library.csv", "text/csv")
        pid = st.selectbox("Open paper", [x["id"] for x in papers], format_func=lambda i: next(x["title"] for x in papers if x["id"] == i)[:100])
        paper = lib.get_paper(pid)
        if paper:
            st.markdown(f"#### {paper['title']}")
            st.write(f"**Authors:** {paper['authors']}  \n**Published:** {paper['published'] or 'n/a'}  \n"
                     f"**Source:** {paper['source']}  \n**Relevance:** {paper['relevance']:.2f}  \n"
                     f"**Status:** {paper['status']}  \n**Analysis mode:** {paper['analysis_mode']}")
            if paper["url"]:
                st.write(f"[Open original]({paper['url']})")
            st.markdown("**Abstract (untrusted source text)**")
            st.text(paper["abstract"] or "Not available in the retrieved source.")
            st.markdown("**Research note**")
            st.markdown(lib.get_note(pid) or "_No note yet._")
    else:
        st.info("No papers yet. Run the agent from the Agent tab.")

# ------------------------------------------------------------------------------------------------ Deadlines
with tab_dead:
    st.subheader("Study & research deadlines")
    with st.form("deadline_form", clear_on_submit=True):
        d1, d2, d3 = st.columns([3, 2, 2])
        title = d1.text_input("Title", placeholder="Project review")
        due = d2.date_input("Due date", value=date.today() + timedelta(days=7))
        kind = d3.selectbox("Type", ["Assignment", "Project review", "Reading deadline", "Report", "Other"])
        if st.form_submit_button("➕ Add deadline"):
            try:
                dm.add_deadline(lib, title, due, kind)
                st.success("Deadline added.")
            except ValueError as exc:
                st.error(str(exc))
    rows = dm.refresh(lib, (lib.get_profile() or {}).get("topic", ""))
    if not rows:
        st.info("No deadlines yet.")
    for d in rows:
        left = d["days_left"]
        badge = {"overdue": "🔴 OVERDUE", "due_soon": "🟠 DUE SOON", "upcoming": "🟢 upcoming", "done": "✅ done"}[d["status"]]
        cA, cB, cC = st.columns([6, 1, 1])
        cA.markdown(f"**{d['title']}** ({d['kind']}) - {d['due_date']} - "
                    f"{left} day(s) left {badge}" if left >= 0 else f"**{d['title']}** ({d['kind']}) - {d['due_date']} - {-left} day(s) overdue {badge}")
        if d["paper_ids"] and d["status"] != "done":
            titles = [lib.get_paper(i)["title"] for i in d["paper_ids"][:3] if lib.get_paper(i)]
            cA.caption("Reading list: " + " | ".join(t[:60] for t in titles))
        if cB.button("Done", key=f"done{d['id']}", disabled=d["status"] == "done"):
            lib.update_deadline(d["id"], status="done")
            st.rerun()
        if cC.button("Remove", key=f"rm{d['id']}"):
            lib.remove_deadline(d["id"])
            st.rerun()

# ------------------------------------------------------------------------------------------------ Brief
with tab_brief:
    st.subheader("Reading brief")
    latest = settings.reports_dir / "reading_brief.md"
    if latest.exists():
        text = latest.read_text(encoding="utf-8")
        st.download_button("⬇ Download brief (Markdown)", text, "reading_brief.md", "text/markdown")
        st.markdown(text)
    else:
        st.info("No brief yet - it is generated automatically at the end of every agent run.")

# ------------------------------------------------------------------------------------------------ Audit
with tab_audit:
    st.subheader("Audit trail (real events from traces/actual_execution.jsonl)")
    run_ids = audit.run_ids()[::-1]
    if not run_ids:
        st.info("No runs recorded yet.")
    else:
        rid = st.selectbox("Run", ["(all)"] + run_ids)
        events = audit.read(None if rid == "(all)" else rid)
        df = pd.DataFrame(events)[["timestamp", "run_id", "trigger", "action", "tool", "input", "result", "status", "error"]]
        st.dataframe(df, use_container_width=True, hide_index=True)
        if audit.path.exists():
            st.download_button("⬇ Download full trace (JSONL)", audit.path.read_text(encoding="utf-8"),
                               "actual_execution.jsonl", "application/json")
        st.markdown("**Past runs**")
        st.dataframe(pd.DataFrame(lib.list_runs()), use_container_width=True, hide_index=True)
