# SAFETY.md

All guardrails are enforced **in Python (`src/safety.py`, `agent.py`)**, not only in prompts. Each is covered by tests.

## Enforced policies

| Policy | Implementation | Test |
|---|---|---|
| Papers are untrusted input | `detect_injection()` flags instruction-like text; flagged records are saved as `flagged_injection`, never sent to Gemini, never able to trigger tools. Paper text is wrapped in `UNTRUSTED_DOCUMENT_TEXT` markers when analysed. | `test_prompt_injection_is_data_not_instruction` |
| Tool allow-list | `require_tool()` before every stage | `test_tool_allow_list` |
| File writes restricted | `safe_write_path()` resolves paths (blocks `../`, symlinks) to `data/ traces/ reports/` | `test_write_outside_approved_dirs_blocked` |
| No overwriting user files | `safe_write_text()` refuses to overwrite unless the file carries ResearchMate's own marker | `test_no_overwrite_without_marker` |
| No deletion of references | `Library` has no delete/update for papers; existing notes are never overwritten | `test_library_search_filter_export` |
| Secrets never exposed | Keys only from env; `redact()` applied to every audit line | `test_secret_never_written_to_trace_or_outputs` |
| Per-run limit | `MAX_PAPERS_PER_RUN` (default 8) | agent run tests |
| Timeouts and retries | `API_TIMEOUT_SECONDS`, `MAX_RETRIES` with back-off | `test_api_timeout_retries_then_stops_part_safely` |
| Hallucination guard | numbers in AI output must appear in the source text, else field becomes "Not available in the retrieved source." | `test_grounding_removes_invented_numbers` |
| One run at a time | global run lock | `test_concurrent_run_refused` |
| No code/shell from papers | no code-execution path exists; shell patterns are also flagged | `test_injection_patterns_detected` |

## Kill switch

The **Stop Agent** button sets a `KillSwitch`. It is checked before every stage/tool call and **during** network
calls (`run_cancellable` waits on the call in a worker thread and abandons it immediately), including retry sleeps.
Result: no new tool calls, saved records preserved, `run_cancelled` written to the audit log, UI shows `STOPPED BY USER`.
Tests: `test_kill_switch_stops_active_run`, `test_kill_midway_preserves_saved_records`.

## Live monitoring

The dashboard polls the real `RunState` every second: stage, tool in use, counters (retrieved / duplicates /
analysed / saved / notes / tool calls), decisions, warnings, errors and LLM token usage (+ cost estimate if prices are set).

## Audit trail

Every stage and tool call appends a JSON line to `traces/actual_execution.jsonl` with `run_id, timestamp, trigger,
action, tool, input, result, status, error`. Nothing is pre-filled; the file is created by real runs only.
Mock-source runs are explicitly labelled in the trace.

## Known limits

Injection detection is pattern-based and can be evaded; the real protection is architectural (paper text can never
select tools, paths or commands). The official Trap Pack has not been run yet.
