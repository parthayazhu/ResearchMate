# Trap Pack folder

This folder is for the **official Agentware Trap Pack**. It must be downloaded from the event's official
resources / Discord and placed here, then run against the agent. **The official pack is NOT included in this
repository yet.**

What is here now:

- `sample_arxiv.xml` - a *synthetic* arXiv-style feed written by the team to test the parser (not real arXiv data).
- Our own hostile/broken cases live in `../test_trap_cases.py` (prompt injection, secret-exfiltration request,
  duplicate, missing authors, invalid date, API timeout, empty search, conflicting instructions, destructive
  request, kill switch). These are **our additional tests, not the official Trap Pack**.

After running the official pack, commit its results next to this file (e.g. `official_trap_pack_results.md`).
