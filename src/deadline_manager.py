"""Deadline tracking: parse dates, compute urgency, attach relevant papers as a reading list."""
from __future__ import annotations

import re
from datetime import date, datetime

from library import Library

DUE_SOON_DAYS = 7


def parse_date(value: str | date) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return datetime.strptime(str(value).strip()[:10], "%Y-%m-%d").date()


def days_left(due: str | date, today: date | None = None) -> int:
    return (parse_date(due) - (today or date.today())).days


def classify(days: int, status: str = "") -> str:
    if status == "done":
        return "done"
    if days < 0:
        return "overdue"
    if days <= DUE_SOON_DAYS:
        return "due_soon"
    return "upcoming"


def add_deadline(lib: Library, title: str, due_date: str | date, kind: str = "Assignment") -> int:
    title = (title or "").strip()
    if not title:
        raise ValueError("Deadline title is required")
    d = parse_date(due_date)  # raises ValueError on bad input
    return lib.add_deadline(title, d.isoformat(), kind)


def _tokens(text: str) -> set[str]:
    return {t for t in re.findall(r"[a-z0-9]{4,}", (text or "").lower())}


def reading_list_for(lib: Library, deadline: dict, topic: str = "", n: int = 5) -> list[int]:
    """Pick the most relevant saved papers for a deadline (title overlap first, then overall relevance)."""
    want = _tokens(deadline["title"]) | _tokens(topic)
    scored = []
    for p in lib.list_papers(limit=500):
        if p["status"] == "flagged_injection":
            continue
        overlap = len(want & _tokens(p["title"] + " " + (p["keywords"] or "")))
        scored.append((overlap, p["relevance"], p["id"]))
    scored.sort(reverse=True)
    return [pid for _, _, pid in scored[:n]]


def refresh(lib: Library, topic: str = "", today: date | None = None) -> list[dict]:
    """Recalculate remaining time/status for every deadline and attach reading lists."""
    today = today or date.today()
    out = []
    for dl in lib.list_deadlines():
        left = days_left(dl["due_date"], today)
        status = classify(left, dl["status"])
        if status != dl["status"]:
            lib.update_deadline(dl["id"], status=status)
        papers = dl["paper_ids"]
        if status != "done":
            papers = reading_list_for(lib, dl, topic)
            lib.update_deadline(dl["id"], paper_ids=papers)
        out.append({**dl, "status": status, "days_left": left, "paper_ids": papers})
    return out
