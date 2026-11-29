"""Reading-brief generation (Markdown). Built only from data already stored by the agent."""
from __future__ import annotations

from datetime import datetime, timezone

from library import Library
from safety import GENERATED_MARKER, NA

URGENCY_ICON = {"overdue": "OVERDUE", "due_soon": "DUE SOON", "upcoming": "upcoming", "done": "done"}


def _field(analysis: dict, key: str) -> str:
    v = (analysis or {}).get(key) or NA
    return v


def generate_brief(lib: Library, run_id: str, topic: str, new_ids: list[int], deadlines: list[dict], stats: dict) -> str:
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    lines = [
        GENERATED_MARKER,
        f"# Reading Brief - {topic}",
        "",
        f"_Generated {now} by run `{run_id}`. All content comes from retrieved paper metadata/abstracts; "
        f"items marked \"{NA}\" were not stated in the source._",
        "",
        "## 1. This run at a glance",
        "",
        f"- Papers retrieved: **{stats.get('retrieved', 0)}**",
        f"- New papers saved: **{stats.get('saved', 0)}**",
        f"- Duplicates skipped: **{stats.get('duplicates', 0)}**",
        f"- Excluded as not relevant: **{stats.get('irrelevant', 0)}**",
        f"- Flagged (untrusted/invalid metadata): **{stats.get('flagged', 0) + stats.get('needs_review', 0)}**",
        f"- Notes generated: **{stats.get('notes', 0)}**",
        "",
    ]

    new = [p for p in (lib.get_paper(i) for i in new_ids) if p]
    new.sort(key=lambda p: p["relevance"], reverse=True)

    lines += ["## 2. Newly discovered papers", ""]
    if not new:
        lines += ["No new matching papers were found in this run.", ""]
    for p in new:
        import json as _json

        a = _json.loads(p.get("analysis_json") or "{}")
        flag = "  \n  **Flag:** " + p["status"] if p["status"] not in ("analysed", "new") else ""
        lines += [
            f"### {p['title']}",
            f"- Authors: {p['authors'] or NA} | Published: {p['published'] or NA} | Relevance: {p['relevance']:.2f}",
            f"- Link: {p['url'] or NA}{flag}",
            f"- **Summary:** {p['summary'] or NA}",
            f"- **Key finding:** {_field(a, 'findings')}",
            f"- **Methodology:** {_field(a, 'methodology')}",
            f"- **Limitation:** {_field(a, 'limitations')}",
            "",
        ]

    lines += ["## 3. Shortlist (highest relevance)", ""]
    if new:
        for p in new[:3]:
            lines.append(f"1. {p['title']} (relevance {p['relevance']:.2f})")
    else:
        lines.append("Nothing new to shortlist.")
    lines.append("")

    older = [p for p in lib.list_papers(limit=200) if p["id"] not in set(new_ids) and p["status"] != "flagged_injection"]
    lines += ["## 4. Previously saved related papers", ""]
    if older:
        for p in older[:5]:
            lines.append(f"- {p['title']} ({p['published'] or 'date n/a'}, relevance {p['relevance']:.2f})")
    else:
        lines.append("Library had no earlier papers.")
    lines.append("")

    lines += ["## 5. Upcoming deadlines", ""]
    active = [d for d in deadlines if d["status"] != "done"]
    if not active:
        lines.append("No deadlines saved.")
    for d in active:
        left = d["days_left"]
        when = f"{left} day(s) left" if left >= 0 else f"{-left} day(s) overdue"
        lines.append(f"- **{d['title']}** ({d['kind']}) - {d['due_date']} - {when} [{URGENCY_ICON.get(d['status'], d['status'])}]")
        for pid in d["paper_ids"][:3]:
            pp = lib.get_paper(pid)
            if pp:
                lines.append(f"  - read: {pp['title']}")
    lines.append("")

    lines += ["## 6. Suggested reading priorities", ""]
    order = []
    for d in sorted(active, key=lambda x: x["days_left"]):
        for pid in d["paper_ids"][:2]:
            if pid not in order:
                order.append(pid)
    for p in new[:3]:
        if p["id"] not in order:
            order.append(p["id"])
    if not order:
        lines.append("No priorities yet - add deadlines or run the agent again.")
    for n, pid in enumerate(order[:6], 1):
        pp = lib.get_paper(pid)
        if pp:
            lines.append(f"{n}. {pp['title']}")
    lines.append("")
    return "\n".join(lines)
