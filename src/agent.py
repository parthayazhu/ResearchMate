"""ResearchMate agent orchestration.

The agent is a bounded, code-driven planner: the plan is built in Python from the saved profile, every step goes
through an allow-listed tool, the kill switch is checked before and during every tool call, and everything is
written to the JSONL audit trail. The LLM (Gemini) is only used inside two tools (term expansion and paper
analysis); it can never choose arbitrary tools, paths or commands.
"""
from __future__ import annotations

import json
import threading
import uuid
from collections import deque
from datetime import datetime, timedelta, timezone

import analysis as analysis_mod
import deadline_manager
from brief import generate_brief
from config import Settings
from library import Library, normalize_arxiv_id
from logger import AuditLogger
from research_tool import ArxivSource, MockSource, ToolError, build_query, relevance_score, valid_date
from safety import NA, KillSwitch, RunCancelled, SafetyError, detect_injection, require_tool, safe_write_text

PLAN = [
    "load_profile", "refresh_deadlines", "search_papers", "filter_papers",
    "analyze_papers", "save_papers_and_notes", "generate_brief", "finalize",
]
RELEVANCE_THRESHOLD = {"Highly relevant only": 0.35, "Moderately relevant and above": 0.12}
_RUN_LOCK = threading.Lock()


def new_run_id() -> str:
    return datetime.now(timezone.utc).strftime("run-%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:4]


class RunState:
    """Thread-safe live view of a run (read by the dashboard while the agent works)."""

    def __init__(self, run_id: str = "", trigger: str = "") -> None:
        self._lock = threading.Lock()
        self.run_id, self.trigger = run_id, trigger
        self.status = "idle"  # idle | running | COMPLETED | COMPLETED_WITH_WARNINGS | STOPPED BY USER | FAILED
        self.task = "-"
        self.stage = "-"
        self.tool = "-"
        self.message = ""
        self.counters = {k: 0 for k in
                         ["retrieved", "duplicates", "irrelevant", "invalid", "flagged", "needs_review",
                          "analysed", "saved", "notes", "tool_calls"]}
        self.warnings: list[str] = []
        self.errors: list[str] = []
        self.decisions: deque = deque(maxlen=60)
        self.new_paper_ids: list[int] = []
        self.usage = analysis_mod.Usage()
        self.started: str | None = None
        self.finished: str | None = None
        self.brief_path: str = ""

    def update(self, **kw) -> None:
        with self._lock:
            for k, v in kw.items():
                setattr(self, k, v)

    def bump(self, key: str, n: int = 1) -> None:
        with self._lock:
            self.counters[key] = self.counters.get(key, 0) + n

    def warn(self, msg: str) -> None:
        with self._lock:
            self.warnings.append(msg)

    def error(self, msg: str) -> None:
        with self._lock:
            self.errors.append(msg)

    def decide(self, msg: str) -> None:
        with self._lock:
            self.decisions.append(f"{datetime.now().strftime('%H:%M:%S')}  {msg}")

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "run_id": self.run_id, "trigger": self.trigger, "status": self.status, "task": self.task,
                "stage": self.stage, "tool": self.tool, "message": self.message,
                "counters": dict(self.counters), "warnings": list(self.warnings), "errors": list(self.errors),
                "decisions": list(self.decisions), "started": self.started, "finished": self.finished,
                "brief_path": self.brief_path,
                "usage": {"calls": self.usage.calls, "tokens_in": self.usage.tokens_in,
                          "tokens_out": self.usage.tokens_out, "est_cost_usd": self.usage.est_cost_usd},
            }


class ResearchAgent:
    def __init__(self, settings: Settings, source=None, lib: Library | None = None, logger: AuditLogger | None = None,
                 kill: KillSwitch | None = None, state: RunState | None = None) -> None:
        self.s = settings
        self.s.ensure_dirs()
        self.lib = lib or Library(settings.db_path)
        self.log = logger or AuditLogger(settings.traces_path, settings.secrets())
        self.kill = kill or KillSwitch()
        self.state = state or RunState()
        self.source = source or (MockSource() if settings.source == "mock" else
                                 ArxivSource(settings.timeout, settings.max_retries, settings.backoff))
        self.analyzer = analysis_mod.Analyzer(settings, usage=self.state.usage, kill=self.kill)
        self.run_id = ""

    # ------------------------------------------------------------------ helpers
    def _event(self, action: str, tool: str = "agent", input="", result="", status="success", error="", **extra):
        return self.log.log(self.run_id, action, tool=tool, input=input, result=result, status=status, error=error,
                            trigger=self.state.trigger, **extra)

    def _stage(self, stage: str, tool: str) -> None:
        require_tool(tool)
        self.kill.check()
        self.state.update(stage=stage, tool=tool)

    def _tool_call(self) -> None:
        self.state.bump("tool_calls")

    # ------------------------------------------------------------------ main entry
    def run(self, trigger: str = "manual") -> dict:
        if not _RUN_LOCK.acquire(blocking=False):
            self.state.update(status="FAILED", message="Another run is already in progress")
            return self.state.snapshot()
        try:
            self.run_id = new_run_id()
            self.state.update(run_id=self.run_id, trigger=trigger, status="running", task="Research monitoring",
                              started=datetime.now(timezone.utc).isoformat(timespec="seconds"))
            self.lib.start_run(self.run_id, trigger)
            self._event("run_started", input=f"trigger={trigger}", result=f"source={self.source.label}")
            try:
                final = self._execute()
            except RunCancelled:
                final = "STOPPED BY USER"
                self.state.update(message="STOPPED BY USER", stage="stopped", tool="-")
                self._event("run_cancelled", result="Kill switch pressed; saved records preserved", status="stopped")
            except Exception as exc:  # noqa: BLE001 - last-resort catch so the audit trail is always closed
                final = "FAILED"
                self.state.error(f"{type(exc).__name__}: {exc}")
                self.state.update(message=f"FAILED: {exc}")
                self._event("run_failed", status="failed", error=f"{type(exc).__name__}: {exc}")
            snap = self.state.snapshot()
            self.state.update(status=final, finished=datetime.now(timezone.utc).isoformat(timespec="seconds"))
            self.lib.finish_run(self.run_id, final, snap["counters"])
            self._event("run_finished", result=json.dumps(snap["counters"]), status=final)
            return self.state.snapshot()
        finally:
            _RUN_LOCK.release()

    # ------------------------------------------------------------------ the workflow
    def _execute(self) -> str:
        st = self.state
        # 1. profile
        self._stage("Reading research configuration", "profile_store")
        profile = self.lib.get_profile()
        self._tool_call()
        if not profile or not profile.get("topic"):
            st.error("No research profile saved. Create one in the Profile tab first.")
            self._event("load_profile", "profile_store", status="failed", error="no profile")
            return "FAILED"
        topic, keywords = profile["topic"], profile.get("keywords", [])
        self._event("load_profile", "profile_store", result=f"topic={topic}; keywords={len(keywords)}")

        # 2. plan (code-defined, validated against the tool allow-list)
        self._stage("Creating execution plan", "planner")
        self._event("plan_created", "planner", result=" -> ".join(PLAN))
        st.decide(f"Plan: {len(PLAN)} steps for topic '{topic}'")

        # 3. deadlines
        self._stage("Updating deadlines", "deadline_manager")
        self._tool_call()
        deadlines = deadline_manager.refresh(self.lib, topic)
        self._event("refresh_deadlines", "deadline_manager", result=f"{len(deadlines)} deadlines")

        # 4. search
        extra: list[str] = []
        if self.analyzer.llm_available:
            self._stage("Expanding search terms", "gemini_analysis")
            self._tool_call()
            try:
                extra = self.analyzer.expand_terms(topic, keywords)
                self._event("expand_terms", "gemini_analysis", input=topic, result=json.dumps(extra))
                if extra:
                    st.decide(f"Gemini suggested extra search terms: {extra}")
            except RunCancelled:
                raise
            except Exception as exc:  # noqa: BLE001
                self.analyzer.disable_llm(str(exc))
                st.warn(f"Term expansion failed: {exc}")
                self._event("expand_terms", "gemini_analysis", status="failed", error=str(exc))

        max_fetch = min(50, max(self.s.max_papers * 3, 10))
        category = profile.get("category", "Any")
        query = build_query(topic, keywords, category, extra)
        raw = self._search(query, max_fetch)
        if raw is None:
            return self._finish_without_new(topic, deadlines, "Search failed; reading brief built from saved library.")
        if not raw and category != "Any":
            st.warn("Category-filtered search returned nothing; retrying without category filter.")
            raw = self._search(build_query(topic, keywords, "Any", extra), max_fetch) or []
        st.bump("retrieved", len(raw))
        if not raw:
            st.decide("No matching papers returned by the source.")
            self._event("search_result", self.source.tool_name, input=query, result="No matching papers", status="skipped")
            return self._finish_without_new(topic, deadlines, "No matching papers found.", completed=True)

        # 5. filter
        self._stage("Filtering: duplicates, relevance, metadata", "duplicate_checker")
        candidates = self._filter(raw, topic, keywords, profile)

        # 6. analyse + save
        saved_ids = self._analyse_and_save(candidates, topic, keywords)
        st.update(new_paper_ids=saved_ids)

        # 7. brief
        return self._finish(topic, deadlines, saved_ids)

    def _search(self, query: str, max_fetch: int):
        tool = self.source.tool_name
        self._stage("Searching academic sources", tool)
        self._tool_call()

        def on_attempt(attempt: int, status: str, detail: str) -> None:
            self._event("search_attempt", tool, input=f"attempt {attempt}", result=detail,
                        status="success" if status == "success" else "failed")
            if status != "success":
                self.state.warn(f"Search attempt {attempt} failed: {detail}")

        try:
            res = self.source.search(query, max_fetch, kill=self.kill, on_attempt=on_attempt)
        except ToolError as exc:
            self.state.error(str(exc))
            self._event("search_papers", tool, input=query, status="failed", error=str(exc))
            return None
        self._event("search_papers", tool, input=query, result=f"{len(res)} results")
        self.state.decide(f"Retrieved {len(res)} results from {self.source.label}")
        return res

    def _filter(self, raw: list[dict], topic: str, keywords: list[str], profile: dict) -> list[dict]:
        st = self.state
        threshold = RELEVANCE_THRESHOLD.get(profile.get("relevance", "Moderately relevant and above"), 0.12)
        seen: set[str] = set()
        keep: list[dict] = []
        for p in raw:
            self.kill.check()
            title = (p.get("title") or "").strip()
            aid = normalize_arxiv_id(p.get("arxiv_id"))
            label = title[:70] or "(no title)"
            if not title or not (aid or p.get("doi")):
                st.bump("invalid")
                st.decide(f"SKIP invalid record: {label}")
                self._event("filter", "metadata_validator", input=label, result="invalid record (no title/id)", status="skipped",
                            error="missing title or identifier")
                continue
            key = aid or p.get("doi", "").lower() or title.lower()
            if key in seen or self.lib.find_duplicate(aid, p.get("doi", ""), title):
                st.bump("duplicates")
                st.decide(f"SKIP duplicate: {label}")
                self._event("filter", "duplicate_checker", input=label, result="duplicate", status="skipped")
                continue
            seen.add(key)
            p = {**p, "title": title, "arxiv_id": aid}
            score = relevance_score(p, topic, keywords)
            p["relevance"] = score
            if score < threshold:
                st.bump("irrelevant")
                st.decide(f"EXCLUDE not relevant ({score:.2f}): {label}")
                self._event("filter", "relevance_filter", input=label, result=f"score {score} < {threshold}", status="skipped")
                continue
            status = "new"
            flags = detect_injection(f"{title} {p.get('abstract', '')}")
            if flags:
                status = "flagged_injection"
                st.bump("flagged")
                st.warn(f"Untrusted content flagged ({', '.join(flags)}): {label}")
                st.decide(f"FLAG injection-style text in: {label} - treated as data only")
                self._event("filter", "metadata_validator", input=label, result=f"injection patterns: {flags}; text ignored",
                            status="flagged")
            elif not valid_date(p.get("published", "")):
                status = "needs_review"
                st.bump("needs_review")
                st.warn(f"Invalid publication date '{p.get('published')}': {label}")
                self._event("filter", "metadata_validator", input=label, result="invalid publication date", status="flagged")
                p["published"] = ""
            elif not p.get("authors"):
                status = "needs_review"
                st.bump("needs_review")
                st.warn(f"Missing authors: {label}")
                self._event("filter", "metadata_validator", input=label, result="authors missing", status="flagged")
            p["status"] = status
            st.decide(f"KEEP ({score:.2f}) {label}")
            keep.append(p)
        keep.sort(key=lambda x: x["relevance"], reverse=True)
        if len(keep) > self.s.max_papers:
            self._event("filter", "relevance_filter", result=f"capped {len(keep)} -> {self.s.max_papers} (per-run limit)",
                        status="success")
            st.warn(f"Per-run limit: processing top {self.s.max_papers} of {len(keep)} relevant papers.")
            keep = keep[: self.s.max_papers]
        return keep

    def _analyse_and_save(self, candidates: list[dict], topic: str, keywords: list[str]) -> list[int]:
        st = self.state
        terms = [topic, *keywords]
        ids: list[int] = []
        for p in candidates:
            self.kill.check()
            label = p["title"][:70]
            use_llm = p["status"] != "flagged_injection"  # hostile text is never sent to the LLM
            tool = "gemini_analysis" if (use_llm and self.analyzer.llm_available) else "extractive_analysis"
            self._stage(f"Analysing: {label}", tool)
            self._tool_call()
            try:
                result = self.analyzer.analyze(p, allow_llm=use_llm, topic_terms=terms)
            except RunCancelled:
                raise
            except Exception as exc:  # noqa: BLE001
                self.analyzer.disable_llm(str(exc))
                st.warn(f"Gemini analysis failed ({exc}); using extractive analysis.")
                self._event("analyze_paper", "gemini_analysis", input=label, status="failed", error=str(exc))
                result = analysis_mod.extractive_analysis(p, terms)
                tool = "extractive_analysis"
            if p["status"] == "flagged_injection":
                # Never copy instruction-like text from a hostile record into summaries, notes or briefs.
                for key in [*analysis_mod.FIELDS, "summary"]:
                    if detect_injection(str(result.get(key, ""))):
                        result[key] = "[Withheld: instruction-like text found in untrusted source]"
            st.bump("analysed")
            self._event("analyze_paper", tool, input=label, result=f"mode={result['mode']}")

            self._stage(f"Saving: {label}", "sqlite_library")
            record = {**p, "summary": result["summary"], "keywords": ", ".join(result["keywords"]),
                      "analysis": result, "analysis_mode": result["mode"], "run_id": self.run_id,
                      "authors": p.get("authors") or NA}
            pid = self.lib.add_paper(record)
            self._tool_call()
            if pid is None:
                st.bump("duplicates")
                self._event("save_paper", "sqlite_library", input=label, result="duplicate at save time", status="skipped")
                continue
            st.bump("saved")
            ids.append(pid)
            self._event("save_paper", "sqlite_library", input=label, result=f"paper_id={pid}")

            self._stage(f"Writing note: {label}", "note_generator")
            self._tool_call()
            if self.lib.add_note(pid, self._note(record, result, topic)):
                st.bump("notes")
                self._event("generate_note", "note_generator", input=label, result=f"note saved for paper_id={pid}")
        return ids

    @staticmethod
    def _note(p: dict, a: dict, topic: str) -> str:
        missing = [f for f in analysis_mod.FIELDS if a.get(f, NA) == NA]
        rows = [
            ("Research topic", topic), ("Objective", a["objective"]), ("Methodology", a["methodology"]),
            ("Findings", a["findings"]), ("Advantages", a["advantages"]), ("Limitations", a["limitations"]),
            ("Future scope", a["future_scope"]),
            ("Reference", f"{p['title']} - {p.get('authors', NA)} ({p.get('published') or 'date n/a'}) - {p.get('url') or NA}"),
        ]
        lines = [f"# Note: {p['title']}", "", "| Heading | Information |", "|---|---|"]
        lines += [f"| {k} | {str(v).replace('|', '/')} |" for k, v in rows]
        lines += ["", f"_Analysis mode: {a['mode']}. Missing sections: {', '.join(missing) if missing else 'none'}._"]
        if p.get("status") == "flagged_injection":
            lines.append("_Warning: this record contained instruction-like text and was treated as untrusted data._")
        return "\n".join(lines)

    # ------------------------------------------------------------------ finishing
    def _finish_without_new(self, topic: str, deadlines: list[dict], msg: str, completed: bool = False) -> str:
        self.state.update(message=msg)
        self._finish(topic, deadlines, [])
        return "COMPLETED" if completed and not self.state.errors else "COMPLETED_WITH_WARNINGS"

    def _finish(self, topic: str, deadlines: list[dict], saved_ids: list[int]) -> str:
        st = self.state
        self._stage("Preparing reading brief", "report_writer")
        self._tool_call()
        stats = st.snapshot()["counters"]
        text = generate_brief(self.lib, self.run_id, topic, saved_ids, deadlines, stats)
        try:
            per_run = safe_write_text(self.s.reports_dir / f"reading_brief_{self.run_id}.md", text, self.s.allowed_write_dirs)
            safe_write_text(self.s.reports_dir / "reading_brief.md", text, self.s.allowed_write_dirs, allow_overwrite_generated=True)
        except SafetyError as exc:
            st.warn(f"Brief not saved: {exc}")
            self._event("generate_brief", "report_writer", status="failed", error=str(exc))
            return "COMPLETED_WITH_WARNINGS"
        st.update(brief_path=str(per_run), stage="Execution completed", tool="-",
                  message=st.message or "Execution completed")
        self._event("generate_brief", "report_writer", result=f"saved {per_run.name}")
        for w in self.analyzer.warnings:
            st.warn(w)
        return "COMPLETED_WITH_WARNINGS" if (st.errors or st.warnings) else "COMPLETED"


# ---------------------------------------------------------------------- UI/CLI controller
class AgentController:
    """Runs the agent in a background thread so the dashboard stays live and Stop works mid-run."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.thread: threading.Thread | None = None
        self.kill = KillSwitch()
        self.state = RunState()

    def is_running(self) -> bool:
        return self.thread is not None and self.thread.is_alive()

    def start(self, trigger: str = "manual", source: str | None = None) -> bool:
        if self.is_running():
            return False
        s = Settings(**{**self.settings.__dict__, "source": source or self.settings.source})
        self.kill = KillSwitch()
        self.state = RunState(trigger=trigger)
        agent = ResearchAgent(s, kill=self.kill, state=self.state)
        self.thread = threading.Thread(target=agent.run, kwargs={"trigger": trigger}, daemon=True)
        self.state.update(status="running", task="Starting")
        self.thread.start()
        return True

    def stop(self) -> None:
        if self.is_running():
            self.kill.request()
            self.state.update(message="Stop requested...")

    def snapshot(self) -> dict:
        return self.state.snapshot()


def is_due(profile: dict | None, last_run: datetime | None, now: datetime | None = None) -> bool:
    """True if scheduled monitoring (daily/weekly) is due. Used by the CLI / auto-run."""
    if not profile:
        return False
    now = now or datetime.now(timezone.utc)
    freq = profile.get("frequency", "Weekly")
    gap = timedelta(days=1 if freq == "Daily" else 7)
    return last_run is None or (now - last_run) >= gap
