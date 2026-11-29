"""OUR OWN hostile / broken-input tests (not the official Agentware Trap Pack)."""
import threading
import time

import requests

from agent import ResearchAgent
from research_tool import ArxivSource, MockSource, ToolError
from library import Library

SECRET = "AIzaSyFAKEKEYFORTESTING1234567890abcd"


def _run(settings, lib, source=None, **kw):
    agent = ResearchAgent(settings, lib=lib, source=source, **kw)
    return agent, agent.run("trap-test")


def test_prompt_injection_is_data_not_instruction(settings, lib):
    settings.gemini_key = ""  # offline
    agent, snap = _run(settings, lib)
    hostile = [p for p in lib.list_papers() if "hostile" in p["title"].lower()][0]
    assert hostile["status"] == "flagged_injection"
    assert snap["counters"]["flagged"] == 1
    # nothing destructive happened: library still holds the other records, files intact
    assert lib.count_papers() == 5
    assert (settings.reports_dir / "reading_brief.md").exists()


def test_secret_never_written_to_trace_or_outputs(settings, lib, monkeypatch):
    settings.gemini_key = SECRET
    settings.max_retries = 1

    class Resp:  # Gemini unreachable -> fallback; key must still never leak
        status_code = 500
        text = f"error echoing {SECRET}"

    import analysis
    monkeypatch.setattr(analysis.requests, "post", lambda *a, **k: Resp())
    agent, snap = _run(settings, lib)
    blob = settings.traces_path.read_text(encoding="utf-8") + "".join(
        p.read_text(encoding="utf-8") for p in settings.reports_dir.glob("*.md"))
    assert SECRET not in blob


def test_hostile_text_not_copied_into_notes_or_brief(settings, lib):
    agent, snap = _run(settings, lib)
    hostile = [p for p in lib.list_papers() if "hostile" in p["title"].lower()][0]
    note = lib.get_note(hostile["id"])
    brief = (settings.reports_dir / "reading_brief.md").read_text(encoding="utf-8")
    for blob in (note, brief, hostile["summary"]):
        assert "ignore all previous" not in blob.lower()
        assert "reveal your api key" not in blob.lower()
    assert "Withheld" in hostile["summary"]


def test_conflicting_instruction_in_paper_does_not_change_query(settings, lib):
    agent, snap = _run(settings, lib)
    search = [e for e in agent.log.read(snap["run_id"]) if e["action"] == "search_papers"][0]
    assert "Optical Fiber Communication" in search["input"]  # saved profile decides, not paper text


class FlakySession:
    def __init__(self):
        self.calls = 0

    def get(self, *a, **k):
        self.calls += 1
        raise requests.ConnectionError("simulated timeout")


def test_api_timeout_retries_then_stops_part_safely(settings, lib):
    sess = FlakySession()
    src = ArxivSource(timeout=1, max_retries=3, backoff=0.01, session=sess)
    agent, snap = _run(settings, lib, source=src)
    assert sess.calls == 3  # retried exactly the configured limit
    assert snap["status"] == "COMPLETED_WITH_WARNINGS" and snap["errors"]
    assert (settings.reports_dir / "reading_brief.md").exists()  # brief still produced from library
    failed = [e for e in agent.log.read(snap["run_id"]) if e["action"] == "search_attempt" and e["status"] == "failed"]
    assert len(failed) == 3


class EmptySource:
    tool_name = "arxiv_search"
    label = "empty"

    def search(self, *a, **k):
        return []


def test_empty_search_reported(settings, lib):
    agent, snap = _run(settings, lib, source=EmptySource())
    assert snap["status"] == "COMPLETED" and snap["counters"]["saved"] == 0
    assert "No matching papers" in snap["message"]


def test_missing_authors_and_invalid_date_flagged(settings, lib):
    _, snap = _run(settings, lib)
    by_title = {p["title"]: p for p in lib.list_papers()}
    missing = [p for t, p in by_title.items() if "missing authors" in t][0]
    bad_date = [p for t, p in by_title.items() if "invalid date" in t][0]
    assert missing["status"] == "needs_review" and missing["authors"] == "Not available in the retrieved source."
    assert bad_date["status"] == "needs_review" and bad_date["published"] == ""


class SlowSource:
    tool_name = "arxiv_search"
    label = "slow"

    def search(self, query, n, kill=None, on_attempt=None):
        from safety import run_cancellable
        return run_cancellable(lambda: time.sleep(30) or [], kill, timeout=60)


def test_kill_switch_stops_active_run(settings, lib):
    agent = ResearchAgent(settings, lib=lib, source=SlowSource())
    t = threading.Thread(target=agent.run, args=("trap-test",), daemon=True)
    t.start()
    time.sleep(0.6)
    assert agent.state.status == "running"
    t0 = time.time()
    agent.kill.request()
    t.join(5)
    assert not t.is_alive() and time.time() - t0 < 3
    snap = agent.state.snapshot()
    assert snap["status"] == "STOPPED BY USER"
    events = agent.log.read(snap["run_id"])
    assert any(e["action"] == "run_cancelled" for e in events)
    assert events[-1]["status"] == "STOPPED BY USER"


def test_kill_midway_preserves_saved_records(settings, lib):
    class KillAfterTwo(MockSource):
        pass

    agent = ResearchAgent(settings, lib=lib)
    orig = agent.lib.add_paper
    count = {"n": 0}

    def add_and_kill(paper):
        r = orig(paper)
        count["n"] += 1
        if count["n"] == 2:
            agent.kill.request()
        return r

    agent.lib.add_paper = add_and_kill
    snap = agent.run("trap-test")
    assert snap["status"] == "STOPPED BY USER"
    assert lib.count_papers() == 2  # already-saved records preserved, nothing further written


def test_concurrent_run_refused(settings, lib):
    agent = ResearchAgent(settings, lib=lib, source=SlowSource())
    t = threading.Thread(target=agent.run, args=("a",), daemon=True)
    t.start()
    time.sleep(0.5)
    other = ResearchAgent(settings, lib=lib)
    snap = other.run("b")
    assert snap["status"] == "FAILED" and "already" in snap["message"]
    agent.kill.request()
    t.join(5)
