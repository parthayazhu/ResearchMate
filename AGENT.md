# AGENT.md

**Track:** T3 - Research & Study  
**Model:** Google Gemini via REST (`GEMINI_MODEL`, default `gemini-2.5-flash`), optional. Offline extractive fallback.  
**Stack:** Python, Streamlit, SQLite, requests, pandas, pytest.

## Architecture

1. **UI** (`app.py`) - profile, run/stop, live monitor, library, deadlines, brief, audit trail.
2. **Orchestration** (`agent.py`) - `ResearchAgent.run()` executes a code-defined plan:
   `load_profile -> refresh_deadlines -> search_papers -> filter_papers -> analyze_papers -> save_papers_and_notes -> generate_brief -> finalize`.
   It runs in a background thread via `AgentController`, so the dashboard updates live and Stop works mid-run.
3. **Tools** - `arxiv_search` / `mock_source_search`, `metadata_validator`, `duplicate_checker`, `relevance_filter`,
   `gemini_analysis` / `extractive_analysis`, `sqlite_library`, `note_generator`, `deadline_manager`, `report_writer`.
4. **AI** (`analysis.py`) - Gemini is used in exactly two places: suggesting up to 5 extra search phrases
   (sanitised) and structured analysis of one abstract (JSON). It cannot choose tools, paths or commands.
5. **Storage/safety** - SQLite (`data/researchmate.db`), JSONL trace (`traces/actual_execution.jsonl`), `safety.py`.

## Autonomy

One trigger runs the whole workflow with no human input between steps. Decisions made in code: skip duplicates,
exclude low-relevance, flag untrusted/invalid records, cap papers per run, retry within limits, degrade to extractive
analysis if Gemini fails, build the brief from the saved library if search fails, and stop on kill switch.
(The plan itself is fixed in code; we do not claim the LLM plans the run.)

## Permissions

| Capability | Allowed |
|---|---|
| Network | arXiv API (read-only) and Gemini API only |
| File writes | `data/`, `traces/`, `reports/` only; never overwrite user files |
| Library | add papers/notes; **no delete/overwrite of papers or notes exists in code** |
| Shell / code execution | none |
| External messages / payments | none |

## Data model

`papers` (id, uid, arxiv_id, doi, title, authors, published, source, url, abstract, summary, keywords, relevance,
status, analysis_mode, added_at, run_id), `notes`, `deadlines`, `runs`, `profile`.
