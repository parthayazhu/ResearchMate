"""Append-only JSONL audit trail. Only real events are written; nothing is pre-filled."""
from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from pathlib import Path

from safety import redact

_MAX = 600


def _clip(value, n: int = _MAX) -> str:
    s = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    return s if len(s) <= n else s[: n - 3] + "..."


class AuditLogger:
    def __init__(self, path: Path, secrets: list[str] | None = None) -> None:
        self.path = Path(path)
        self.secrets = list(secrets or [])
        self._lock = threading.Lock()
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def log(
        self,
        run_id: str,
        action: str,
        tool: str = "",
        input: object = "",  # noqa: A002
        result: object = "",
        status: str = "success",
        error: str = "",
        trigger: str = "",
        **extra,
    ) -> dict:
        event = {
            "run_id": run_id,
            "timestamp": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "trigger": trigger,
            "action": action,
            "tool": tool,
            "input": _clip(input),
            "result": _clip(result),
            "status": status,
            "error": _clip(error, 400),
        }
        if extra:
            event["extra"] = json.loads(json.dumps(extra, default=str))
        line = redact(json.dumps(event, ensure_ascii=False), self.secrets)
        with self._lock:
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        return json.loads(line)

    def read(self, run_id: str | None = None, limit: int | None = None) -> list[dict]:
        if not self.path.exists():
            return []
        events: list[dict] = []
        with self._lock:
            lines = self.path.read_text(encoding="utf-8").splitlines()
        for line in lines:
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            if run_id is None or ev.get("run_id") == run_id:
                events.append(ev)
        return events[-limit:] if limit else events

    def run_ids(self) -> list[str]:
        seen: list[str] = []
        for ev in self.read():
            rid = ev.get("run_id")
            if rid and rid not in seen:
                seen.append(rid)
        return seen
