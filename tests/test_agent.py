import json
import threading
import time
from pathlib import Path

import pytest
import requests

import analysis as A
import deadline_manager as dm
from agent import ResearchAgent, RunState, is_due
from logger import AuditLogger
from research_tool import ArxivSource, MockSource, ToolError, build_query, parse_arxiv_atom, relevance_score, valid_date
from safety import NA, KillSwitch

FIXTURE = Path(__file__).parent / "trap_pack" / "sample_arxiv.xml"


# ----------------------------------------------------------------- parsing / query
def test_parse_arxiv_atom_fixture():
    papers = parse_arxiv_atom(FIXTURE.read_text(encoding="utf-8"))
    assert len(papers) == 2
    p = papers[0]
    assert p["arxiv_id"] == "9901.00001"  # version stripped
    assert p["title"] == "Synthetic Paper On Fiber Dispersion"  # whitespace collapsed
    assert p["authors"] == "Test Author One, Test Author Two"
    assert p["doi"] == "10.0000/synthetic.1"
    assert papers[1]["authors"] == ""


def test_parse_malformed_xml_raises():
    with pytest.raises(ToolError):
        parse_arxiv_atom("<feed><entry>")


def test_build_query_and_sanitising():
    q = build_query('Optical "Fiber"; DROP', ["dispersion"], "Physics")
    assert 'all:"dispersion"' in q and "cat:physics.*" in q
    assert '"' not in q.split('all:"')[1].split('"')[0]
    with pytest.raises(ValueError):
        build_query("", [])


def test_valid_date():
    assert valid_date("2026-11-20") and not valid_date("31-31-2026") and not valid_date("")


def test_relevance_ranks_topic_papers_higher():
    on = {"title": "Dispersion in optical fiber", "abstract": "optical fiber dispersion compensation"}
    off = {"title": "Bread", "abstract": "yeast dough"}
    assert relevance_score(on, "Optical Fiber Communication", ["dispersion"]) > relevance_score(off, "Optical Fiber Communication", ["dispersion"])


# ----------------------------------------------------------------- end-to-end (mock source)
def run_agent(settings, lib, **kw):
    agent = ResearchAgent(settings, lib=lib, **kw)
    return agent, agent.run("test")


def test_full_autonomous_run_mock(settings, lib):
    agent, snap = run_agent(settings, lib)
    c = snap["counters"]
    assert snap["status"] in ("COMPLETED", "COMPLETED_WITH_WARNINGS")
    assert c["retrieved"] == 8
    assert c["duplicates"] == 1 and c["invalid"] == 1 and c["irrelevant"] == 1
    assert c["saved"] == 5 and c["notes"] == 5 and c["analysed"] == 5
    assert lib.count_papers() == 5 and lib.count_notes() == 5
    brief = Path(snap["brief_path"])
    assert brief.exists() and "Reading Brief" in brief.read_text(encoding="utf-8")
    assert (settings.reports_dir / "reading_brief.md").exists()
    assert lib.find_duplicate_records() == []


def test_second_run_skips_everything_as_duplicates(settings, lib):
    run_agent(settings, lib)
    _, snap = run_agent(settings, lib)
    assert snap["counters"]["saved"] == 0
    assert lib.count_papers() == 5


def test_audit_trail_complete_and_real(settings, lib):
    agent, snap = run_agent(settings, lib)
    events = agent.log.read(snap["run_id"])
    actions = [e["action"] for e in events]
    assert actions[0] == "run_started" and actions[-1] == "run_finished"
    for needed in ["load_profile", "plan_created", "search_papers", "analyze_paper", "save_paper", "generate_note", "generate_brief"]:
        assert needed in actions
    for e in events:
        for field in ("run_id", "timestamp", "trigger", "action", "tool", "input", "result", "status", "error"):
            assert field in e
    # mock data must be visibly labelled in the trace
    assert any(e["tool"] == "mock_source_search" for e in events)


def test_no_profile_fails_safely(settings):
    from library import Library
    lib = Library(settings.db_path)
    _, snap = run_agent(settings, lib)
    assert snap["status"] == "FAILED" and any("profile" in e.lower() for e in snap["errors"])


def test_deadlines_get_reading_lists(settings, lib):
    dm.add_deadline(lib, "Optical dispersion project review", "2099-12-05", "Project")
    _, snap = run_agent(settings, lib)
    dl = dm.refresh(lib, "Optical Fiber Communication")[0]
    assert dl["paper_ids"] and dl["status"] == "upcoming"
    assert "Optical dispersion project review" in Path(snap["brief_path"]).read_text(encoding="utf-8")


# ----------------------------------------------------------------- deadline logic
def test_deadline_classification():
    from datetime import date
    today = date(2026, 11, 29)
    assert dm.classify(dm.days_left("2026-11-28", today)) == "overdue"
    assert dm.classify(dm.days_left("2026-12-05", today)) == "due_soon"
    assert dm.classify(dm.days_left("2026-12-30", today)) == "upcoming"
    assert dm.classify(5, "done") == "done"
    with pytest.raises(ValueError):
        dm.parse_date("not a date")


# ----------------------------------------------------------------- analysis
def test_extractive_never_invents():
    paper = {"title": "T", "abstract": "We propose a filter. It works well in simulation."}
    a = A.extractive_analysis(paper)
    assert a["limitations"] == NA and a["future_scope"] == NA


def test_grounding_removes_invented_numbers():
    src = "We observed a 3 dB gain."
    out, problems = A.enforce_grounding({f: NA for f in A.FIELDS} | {"findings": "Gain of 7 dB achieved", "summary": "3 dB gain"}, src)
    assert out["findings"] == NA and out["summary"] == "3 dB gain" and problems


def test_gemini_path_with_mocked_http(settings, monkeypatch):
    settings.gemini_key = "AIzaFAKEFAKEFAKEFAKEFAKEFAKEFAKE12"
    body = {f: "Stated in abstract." for f in A.FIELDS} | {"summary": "Short summary.", "keywords": ["a", "b"], "findings": "Reached 99 percent"}

    class Resp:
        status_code = 200
        def json(self):
            return {"candidates": [{"content": {"parts": [{"text": json.dumps(body)}]}}],
                    "usageMetadata": {"promptTokenCount": 100, "candidatesTokenCount": 50}}

    monkeypatch.setattr(A.requests, "post", lambda *a, **k: Resp())
    an = A.Analyzer(settings)
    res = an.analyze({"title": "T", "abstract": "We reached something."})
    assert res["mode"].startswith("gemini") and res["findings"] == NA  # 99 not in source -> removed
    assert an.usage.tokens_in == 100 and an.usage.calls == 1


def test_gemini_failure_falls_back_to_extractive(settings, lib, monkeypatch):
    settings.gemini_key = "AIzaFAKEFAKEFAKEFAKEFAKEFAKEFAKE12"
    settings.max_retries = 1

    class Resp:
        status_code = 404
        text = "model not found"

    monkeypatch.setattr(A.requests, "post", lambda *a, **k: Resp())
    _, snap = run_agent(settings, lib)
    assert snap["status"] in ("COMPLETED", "COMPLETED_WITH_WARNINGS") and snap["counters"]["saved"] == 5
    assert any("extractive" in w.lower() for w in snap["warnings"])


# ----------------------------------------------------------------- library
def test_library_search_filter_export(settings, lib):
    run_agent(settings, lib)
    assert lib.list_papers(search="amplifier")
    assert lib.list_papers(year="2026") and not lib.list_papers(year="1999")
    assert lib.export_csv().startswith("id,title")
    pid = lib.list_papers()[0]["id"]
    assert lib.add_note(pid, "x") is False  # no overwrite of existing notes


def test_is_due():
    from datetime import datetime, timedelta, timezone
    now = datetime.now(timezone.utc)
    assert is_due({"frequency": "Daily"}, None)
    assert not is_due({"frequency": "Weekly"}, now - timedelta(days=2))
    assert is_due({"frequency": "Weekly"}, now - timedelta(days=8))
