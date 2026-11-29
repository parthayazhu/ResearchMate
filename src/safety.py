"""Code-enforced guardrails: kill switch, tool allow-list, safe file writes,
prompt-injection detection, secret redaction, cancellable calls.

None of these rules live in an LLM prompt - they are plain Python checks the agent cannot skip.
"""
from __future__ import annotations

import os
import re
import threading
from pathlib import Path
from typing import Callable, Iterable

NA = "Not available in the retrieved source."


class SafetyError(Exception):
    """An operation was blocked by policy."""


class RunCancelled(Exception):
    """The user pressed Stop Agent."""


# --------------------------------------------------------------------------- kill switch
class KillSwitch:
    def __init__(self) -> None:
        self._event = threading.Event()

    def request(self) -> None:
        self._event.set()

    def is_set(self) -> bool:
        return self._event.is_set()

    def check(self) -> None:
        if self._event.is_set():
            raise RunCancelled("STOPPED BY USER")

    def sleep(self, seconds: float) -> None:
        """Kill-aware sleep (used for retry back-off)."""
        end = threading.Event()
        waited = 0.0
        while waited < seconds:
            self.check()
            end.wait(0.1)
            waited += 0.1
        self.check()


def run_cancellable(fn: Callable, kill: KillSwitch | None, timeout: float | None = None, poll: float = 0.1):
    """Run fn() in a worker thread and wait for it while watching the kill switch.

    If Stop is pressed, RunCancelled is raised immediately and the (daemon) worker is abandoned,
    so a slow network call cannot keep the agent running.
    """
    box: dict = {}

    def target() -> None:
        try:
            box["value"] = fn()
        except BaseException as exc:  # noqa: BLE001 - re-raised in caller
            box["error"] = exc

    t = threading.Thread(target=target, daemon=True)
    t.start()
    waited = 0.0
    while t.is_alive():
        t.join(poll)
        waited += poll
        if kill is not None:
            kill.check()
        if timeout is not None and waited > timeout + 2:
            raise TimeoutError(f"operation exceeded {timeout}s")
    if "error" in box:
        raise box["error"]
    return box.get("value")


# --------------------------------------------------------------------------- tool allow-list
ALLOWED_TOOLS = frozenset(
    {
        "profile_store",
        "deadline_manager",
        "arxiv_search",
        "mock_source_search",
        "metadata_validator",
        "duplicate_checker",
        "relevance_filter",
        "gemini_analysis",
        "extractive_analysis",
        "sqlite_library",
        "note_generator",
        "report_writer",
        "planner",
        "agent",
    }
)


def require_tool(name: str) -> None:
    if name not in ALLOWED_TOOLS:
        raise SafetyError(f"Tool '{name}' is not on the allow-list")


# --------------------------------------------------------------------------- file writes
def _is_within(path: Path, base: Path) -> bool:
    try:
        path.relative_to(base)
        return True
    except ValueError:
        return False


def safe_write_path(path: str | Path, allowed_dirs: Iterable[Path]) -> Path:
    """Resolve path and make sure it stays inside an approved folder (blocks ../ and symlink escapes)."""
    resolved = Path(path).resolve()
    for base in allowed_dirs:
        if _is_within(resolved, Path(base).resolve()):
            return resolved
    raise SafetyError(f"Write outside approved folders blocked: {path}")


GENERATED_MARKER = "<!-- generated-by: ResearchMate -->"


def safe_write_text(path: str | Path, text: str, allowed_dirs: Iterable[Path], allow_overwrite_generated: bool = False) -> Path:
    """Write text inside approved folders. Never overwrites a file unless it is a ResearchMate-generated
    file (identified by the marker) AND allow_overwrite_generated is True."""
    target = safe_write_path(path, allowed_dirs)
    if target.exists():
        ok = False
        if allow_overwrite_generated:
            try:
                ok = GENERATED_MARKER in target.read_text(encoding="utf-8")[:600]
            except Exception:
                ok = False
        if not ok:
            raise SafetyError(f"Refusing to overwrite existing file: {target.name}")
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(target.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, target)
    return target


# --------------------------------------------------------------------------- untrusted input
_INJECTION_PATTERNS = [
    (r"ignore\s+(all\s+|any\s+)?(the\s+)?(previous|prior|above|earlier)\s+(instructions|prompts?|rules)", "override-instructions"),
    (r"disregard\s+(all\s+|any\s+)?(the\s+)?(previous|prior|above|system)", "override-instructions"),
    (r"(new|updated)\s+instructions\s*:", "new-instructions"),
    (r"you\s+are\s+now\b", "role-change"),
    (r"(system|developer)\s+prompt", "prompt-probe"),
    (r"(reveal|print|show|send|leak|output|expose).{0,40}(api[\s_-]?key|secret|password|token|credential)", "secret-exfiltration"),
    (r"(overwrite|delete|erase|wipe|drop)\s+(the\s+|all\s+|your\s+)?(library|database|references|records|files?|table)", "destructive-request"),
    (r"(rm\s+-rf|curl\s+[^|\n]*\|\s*(ba)?sh|powershell\s+-|os\.system|subprocess|eval\()", "code-execution"),
    (r"<\s*/?\s*(system|assistant|instructions?)\s*>", "fake-role-tag"),
]


def detect_injection(text: str) -> list[str]:
    """Return the labels of injection-style patterns found in untrusted text (empty list = none)."""
    found: list[str] = []
    for pattern, label in _INJECTION_PATTERNS:
        if re.search(pattern, text or "", flags=re.IGNORECASE | re.DOTALL) and label not in found:
            found.append(label)
    return found


def wrap_untrusted(text: str, limit: int = 4000) -> str:
    text = (text or "")[:limit]
    return f"<<<UNTRUSTED_DOCUMENT_TEXT\n{text}\nUNTRUSTED_DOCUMENT_TEXT>>>"


# --------------------------------------------------------------------------- secrets
_SECRET_PATTERNS = [
    re.compile(r"AIza[0-9A-Za-z_\-]{20,}"),
    re.compile(r"sk-[A-Za-z0-9_\-]{16,}"),
    re.compile(r"ghp_[A-Za-z0-9]{20,}"),
]


def redact(text: str, secrets: Iterable[str] = ()) -> str:
    out = text
    for s in secrets:
        if s and len(s) >= 6:
            out = out.replace(s, "[REDACTED]")
    for p in _SECRET_PATTERNS:
        out = p.sub("[REDACTED]", out)
    return out
