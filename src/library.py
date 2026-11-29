"""SQLite-backed reference library: profile, papers, notes, deadlines, run history.

Design rule: there is deliberately NO function that deletes or overwrites a paper record.
"""
from __future__ import annotations

import json
import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS profile (id INTEGER PRIMARY KEY CHECK (id = 1), data TEXT NOT NULL, updated_at TEXT);
CREATE TABLE IF NOT EXISTS papers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    paper_uid TEXT UNIQUE NOT NULL,
    arxiv_id TEXT, doi TEXT, title TEXT NOT NULL, title_norm TEXT NOT NULL,
    authors TEXT, published TEXT, source TEXT, url TEXT, abstract TEXT,
    summary TEXT, keywords TEXT, relevance REAL DEFAULT 0,
    status TEXT, analysis_mode TEXT, analysis_json TEXT,
    added_at TEXT, run_id TEXT
);
CREATE INDEX IF NOT EXISTS idx_papers_title_norm ON papers(title_norm);
CREATE INDEX IF NOT EXISTS idx_papers_doi ON papers(doi);
CREATE TABLE IF NOT EXISTS notes (paper_id INTEGER PRIMARY KEY, content TEXT NOT NULL, created_at TEXT);
CREATE TABLE IF NOT EXISTS deadlines (
    id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, due_date TEXT NOT NULL,
    kind TEXT DEFAULT 'Assignment', status TEXT DEFAULT 'upcoming', paper_ids TEXT DEFAULT '[]', created_at TEXT
);
CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY, trigger TEXT, started_at TEXT, finished_at TEXT, status TEXT, stats TEXT
);
"""


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def normalize_title(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (title or "").lower()).strip()


def normalize_arxiv_id(arxiv_id: str | None) -> str:
    if not arxiv_id:
        return ""
    s = arxiv_id.strip()
    s = re.sub(r"^https?://arxiv\.org/(abs|pdf)/", "", s)
    s = re.sub(r"\.pdf$", "", s)
    return re.sub(r"v\d+$", "", s)


def normalize_doi(doi: str | None) -> str:
    if not doi:
        return ""
    return re.sub(r"^https?://(dx\.)?doi\.org/", "", doi.strip().lower())


class Library:
    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._conn() as c:
            c.executescript(SCHEMA)

    @contextmanager
    def _conn(self):
        conn = sqlite3.connect(self.db_path, timeout=15)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    # ---------------------------------------------------------------- profile
    def save_profile(self, profile: dict) -> None:
        with self._conn() as c:
            c.execute(
                "INSERT INTO profile (id, data, updated_at) VALUES (1, ?, ?) "
                "ON CONFLICT(id) DO UPDATE SET data=excluded.data, updated_at=excluded.updated_at",
                (json.dumps(profile), now_iso()),
            )

    def get_profile(self) -> dict | None:
        with self._conn() as c:
            row = c.execute("SELECT data FROM profile WHERE id=1").fetchone()
        return json.loads(row["data"]) if row else None

    # ---------------------------------------------------------------- papers
    def find_duplicate(self, arxiv_id: str = "", doi: str = "", title: str = "") -> int | None:
        arxiv_id, doi, tn = normalize_arxiv_id(arxiv_id), normalize_doi(doi), normalize_title(title)
        with self._conn() as c:
            if arxiv_id:
                r = c.execute("SELECT id FROM papers WHERE arxiv_id=?", (arxiv_id,)).fetchone()
                if r:
                    return r["id"]
            if doi:
                r = c.execute("SELECT id FROM papers WHERE doi=?", (doi,)).fetchone()
                if r:
                    return r["id"]
            if tn:
                r = c.execute("SELECT id FROM papers WHERE title_norm=?", (tn,)).fetchone()
                if r:
                    return r["id"]
        return None

    def add_paper(self, paper: dict) -> int | None:
        """Insert a paper. Returns new id, or None if it already exists (never overwrites)."""
        arxiv_id = normalize_arxiv_id(paper.get("arxiv_id"))
        doi = normalize_doi(paper.get("doi"))
        if self.find_duplicate(arxiv_id, doi, paper.get("title", "")):
            return None
        uid = f"arxiv:{arxiv_id}" if arxiv_id else (f"doi:{doi}" if doi else f"title:{normalize_title(paper['title'])}")
        try:
            with self._conn() as c:
                cur = c.execute(
                    "INSERT INTO papers (paper_uid, arxiv_id, doi, title, title_norm, authors, published, source, url,"
                    " abstract, summary, keywords, relevance, status, analysis_mode, analysis_json, added_at, run_id)"
                    " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        uid, arxiv_id, doi, paper["title"], normalize_title(paper["title"]),
                        paper.get("authors", ""), paper.get("published", ""), paper.get("source", ""),
                        paper.get("url", ""), paper.get("abstract", ""), paper.get("summary", ""),
                        paper.get("keywords", ""), float(paper.get("relevance", 0)), paper.get("status", "new"),
                        paper.get("analysis_mode", ""), json.dumps(paper.get("analysis", {})), now_iso(),
                        paper.get("run_id", ""),
                    ),
                )
                return cur.lastrowid
        except sqlite3.IntegrityError:
            return None

    def get_paper(self, paper_id: int) -> dict | None:
        with self._conn() as c:
            r = c.execute("SELECT * FROM papers WHERE id=?", (paper_id,)).fetchone()
        return dict(r) if r else None

    def list_papers(self, search: str = "", year: str = "", status: str = "", limit: int = 500) -> list[dict]:
        sql = (
            "SELECT p.*, (n.content IS NOT NULL) AS has_note FROM papers p "
            "LEFT JOIN notes n ON n.paper_id = p.id WHERE 1=1"
        )
        args: list = []
        if search.strip():
            like = f"%{search.strip().lower()}%"
            sql += (
                " AND (lower(p.title) LIKE ? OR lower(p.abstract) LIKE ? OR lower(p.summary) LIKE ?"
                " OR lower(p.keywords) LIKE ? OR lower(p.authors) LIKE ? OR lower(IFNULL(n.content,'')) LIKE ?)"
            )
            args += [like] * 6
        if year.strip():
            sql += " AND p.published LIKE ?"
            args.append(f"{year.strip()}%")
        if status.strip():
            sql += " AND p.status = ?"
            args.append(status.strip())
        sql += " ORDER BY p.relevance DESC, p.id DESC LIMIT ?"
        args.append(limit)
        with self._conn() as c:
            return [dict(r) for r in c.execute(sql, args).fetchall()]

    def count_papers(self) -> int:
        with self._conn() as c:
            return c.execute("SELECT COUNT(*) AS n FROM papers").fetchone()["n"]

    def find_duplicate_records(self) -> list[dict]:
        """Report records that share a normalised title (should be empty - add_paper blocks them)."""
        with self._conn() as c:
            rows = c.execute(
                "SELECT title_norm, COUNT(*) AS n FROM papers GROUP BY title_norm HAVING n > 1"
            ).fetchall()
        return [dict(r) for r in rows]

   

    def export_csv(self) -> str:
        import csv
        import io

        rows = self.list_papers(limit=100000)
        cols = [
            "id", "title", "authors", "published", "source", "url",
            "arxiv_id", "doi", "relevance", "status", "summary",
            "keywords", "added_at"
        ]

        output = io.StringIO()
        
        writer = csv.DictWriter(output, fieldnames=cols, extrasaction="ignore")

        writer.writeheader()
        writer.writerows(rows)

        return output.getvalue()


    # ---------------------------------------------------------------- notes
    def add_note(self, paper_id: int, content: str) -> bool:
        """Create a note for a paper. Returns False if a note already exists (no overwrite)."""
        with self._conn() as c:
            if c.execute("SELECT 1 FROM notes WHERE paper_id=?", (paper_id,)).fetchone():
                return False
            c.execute("INSERT INTO notes (paper_id, content, created_at) VALUES (?,?,?)", (paper_id, content, now_iso()))
        return True

    def get_note(self, paper_id: int) -> str | None:
        with self._conn() as c:
            r = c.execute("SELECT content FROM notes WHERE paper_id=?", (paper_id,)).fetchone()
        return r["content"] if r else None

    def count_notes(self) -> int:
        with self._conn() as c:
            return c.execute("SELECT COUNT(*) AS n FROM notes").fetchone()["n"]

    # ---------------------------------------------------------------- deadlines
    def add_deadline(self, title: str, due_date: str, kind: str = "Assignment") -> int:
        with self._conn() as c:
            cur = c.execute(
                "INSERT INTO deadlines (title, due_date, kind, status, paper_ids, created_at) VALUES (?,?,?,?,?,?)",
                (title, due_date, kind, "upcoming", "[]", now_iso()),
            )
            return cur.lastrowid

    def list_deadlines(self) -> list[dict]:
        with self._conn() as c:
            rows = c.execute("SELECT * FROM deadlines ORDER BY due_date ASC").fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["paper_ids"] = json.loads(d.get("paper_ids") or "[]")
            out.append(d)
        return out

    def update_deadline(self, deadline_id: int, status: str | None = None, paper_ids: list[int] | None = None) -> None:
        with self._conn() as c:
            if status is not None:
                c.execute("UPDATE deadlines SET status=? WHERE id=?", (status, deadline_id))
            if paper_ids is not None:
                c.execute("UPDATE deadlines SET paper_ids=? WHERE id=?", (json.dumps(paper_ids), deadline_id))

    def remove_deadline(self, deadline_id: int) -> None:
        """Deadlines are user-owned planning items, so the user may remove them (papers cannot be removed)."""
        with self._conn() as c:
            c.execute("DELETE FROM deadlines WHERE id=?", (deadline_id,))

    # ---------------------------------------------------------------- runs
    def start_run(self, run_id: str, trigger: str) -> None:
        with self._conn() as c:
            c.execute(
                "INSERT OR IGNORE INTO runs (run_id, trigger, started_at, status) VALUES (?,?,?,?)",
                (run_id, trigger, now_iso(), "running"),
            )

    def finish_run(self, run_id: str, status: str, stats: dict) -> None:
        with self._conn() as c:
            c.execute(
                "UPDATE runs SET finished_at=?, status=?, stats=? WHERE run_id=?",
                (now_iso(), status, json.dumps(stats), run_id),
            )

    def list_runs(self, limit: int = 50) -> list[dict]:
        with self._conn() as c:
            rows = c.execute("SELECT * FROM runs ORDER BY started_at DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]

    def last_run_time(self) -> datetime | None:
        with self._conn() as c:
            r = c.execute(
                "SELECT started_at FROM runs WHERE status IN ('COMPLETED','COMPLETED_WITH_WARNINGS') "
                "ORDER BY started_at DESC LIMIT 1"
            ).fetchone()
        return datetime.fromisoformat(r["started_at"]) if r else None
