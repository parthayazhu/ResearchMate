# ResearchMate - Autonomous Research & Study Agent (Track T3)

*From finding research papers to managing the entire research workflow - automatically.*

ResearchMate is **not a chatbot**. You save a research profile once; the agent then plans and runs a full
workflow on its own: search arXiv -> check duplicates -> filter by relevance -> analyse abstracts -> save to a
SQLite reference library -> write structured notes -> update deadlines -> write a Markdown reading brief,
recording every step in a real audit trail. You can watch it live and stop it at any moment.

## Quick start (about 5 minutes)

```bash
git clone <your-repo-url> && cd ResearchMate
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env                                    # optionally add GEMINI_API_KEY
streamlit run src/app.py
```

1. **Profile** tab -> save the (pre-filled) Optical Fiber Communication profile.
2. **Deadlines** tab -> add e.g. "Project review".
3. **Agent** tab -> choose the source and press **Run agent**. Watch the live monitor; press **Stop Agent** to cancel.
4. See results in **Library**, **Reading Brief** and **Audit Trail**.

### No API key? No internet? Judges' mode

Pick **"Mock fixtures"** in the Agent tab (or `python src/cli.py --source mock --seed-demo-profile`).
Mock records are clearly labelled `[MOCK]` / `source=mock-fixture` and the trace shows `mock_source_search`,
so they can never be mistaken for real arXiv results. They include deliberately hostile/broken records
(prompt injection, duplicate, missing authors, bad date, empty record) so the guardrails can be seen working.
Without `GEMINI_API_KEY` the agent uses an offline **extractive** analyser (also labelled in every record).

### Headless / scheduled run

```bash
python src/cli.py --source arxiv --only-if-due     # respects the profile's Daily / Weekly setting
```
Put that in cron / Task Scheduler / a CI schedule for continuous monitoring.

## Tests

```bash
python -m pytest -q tests
```
35 tests cover parsing, duplicate detection, relevance, analysis grounding, deadlines, the full autonomous run,
retry limits, kill switch (mid-run), file-write guardrails, secret redaction and hostile inputs.
Our own hostile cases are in `tests/test_trap_cases.py`. The **official Agentware Trap Pack is not included**;
see `tests/trap_pack/README.md` for where to put it.

## Deploy

**Streamlit Community Cloud (easiest):** push the repo to public GitHub -> share.streamlit.io -> *New app* ->
repo, branch `main`, main file `src/app.py` -> *Advanced settings -> Secrets*:
```toml
GEMINI_API_KEY = "your-key"
```
**Docker:** `docker build -t researchmate . && docker run -p 8501:8501 -e GEMINI_API_KEY=... researchmate`

Note: on free hosts the container disk is ephemeral - the SQLite library and traces reset when the app restarts.
Use the CSV / JSONL download buttons to keep results.

## Costs and requirements

- Python 3.10+. Mock mode: free, offline.
- arXiv API: free (no key). Gemini API: bring your own key; a run makes at most `MAX_PAPERS_PER_RUN + 1` small
  text calls (default 9). The dashboard shows token counts and an optional cost estimate if you set
  `GEMINI_PRICE_IN_PER_M` / `GEMINI_PRICE_OUT_PER_M`. Judges never need your credentials.
- Model name is configurable (`GEMINI_MODEL`); if Gemini fails, the agent logs it and falls back to extractive analysis.

## Limitations (honest list)

- arXiv is the only live source (not every publisher). Analysis uses **abstracts and metadata only**, not full-text PDFs.
- Monitoring runs on demand or via the CLI schedule; there is no always-on background daemon in the UI.
- Extractive analysis is keyword-cue based and leaves fields as "Not available in the retrieved source." when unsure.
- Relevance scoring is keyword/phrase overlap, not semantic embeddings.

## Repo map

`src/agent.py` orchestration + live state - `research_tool.py` arXiv/mock tools - `analysis.py` Gemini/extractive
- `library.py` SQLite - `deadline_manager.py` - `brief.py` - `safety.py` guardrails/kill switch - `logger.py` audit trail
- `app.py` Streamlit UI - `cli.py` headless runner. See `AGENT.md` and `SAFETY.md`.

License: MIT.



## Safety and Trust Features

ResearchMate includes built-in safety mechanisms to ensure controlled and reliable research workflows.

- **Prompt Injection Protection:** Research papers are treated as untrusted input. Suspicious instructions are detected and flagged.
- **Tool Allow-list:** Only approved tools can be used during agent execution.
- **File Protection:** File writes are restricted to approved directories, and existing user files are protected from unintended overwriting.
- **Secret Protection:** API keys are loaded through environment variables, and sensitive values are redacted from audit logs.
- **Execution Limits:** Paper limits, API timeouts, retry limits and a single-run lock help prevent uncontrolled execution.
- **Hallucination Guard:** Unsupported numerical claims are rejected during analysis.
- **Kill Switch:** Users can stop an active agent run using the Stop Agent button.
- **Audit Trail:** Agent activities and tool calls are recorded in a JSONL execution trace.

For detailed safety implementation and tests, see [SAFETY.md](SAFETY.md).
