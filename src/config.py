"""Central settings for ResearchMate. Secrets come only from environment variables / .env."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_ROOT = Path(os.environ.get("RESEARCHMATE_HOME", Path(__file__).resolve().parent.parent)).resolve()


def load_env(root: Path | None = None) -> None:
    """Load .env (if python-dotenv is installed). Never fails if it is missing."""
    try:
        from dotenv import load_dotenv

        load_dotenv((root or DEFAULT_ROOT) / ".env", override=False)
    except Exception:
        pass


def _f(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return default


def _i(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


@dataclass
class Settings:
    root: Path = field(default_factory=lambda: DEFAULT_ROOT)
    gemini_key: str = field(default_factory=lambda: os.environ.get("GEMINI_API_KEY", ""))
    gemini_model: str = field(default_factory=lambda: os.environ.get("GEMINI_MODEL", "gemini-2.5-flash"))
    source: str = field(default_factory=lambda: os.environ.get("RESEARCHMATE_SOURCE", "arxiv"))
    max_papers: int = field(default_factory=lambda: _i("MAX_PAPERS_PER_RUN", 8))
    max_retries: int = field(default_factory=lambda: _i("MAX_RETRIES", 3))
    timeout: float = field(default_factory=lambda: _f("API_TIMEOUT_SECONDS", 20.0))
    backoff: float = field(default_factory=lambda: _f("RETRY_BACKOFF_SECONDS", 1.5))
    # Optional price config (USD per 1M tokens) so the dashboard can show an estimate.
    price_in_per_m: float = field(default_factory=lambda: _f("GEMINI_PRICE_IN_PER_M", 0.0))
    price_out_per_m: float = field(default_factory=lambda: _f("GEMINI_PRICE_OUT_PER_M", 0.0))

    @property
    def data_dir(self) -> Path:
        return self.root / "data"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "researchmate.db"

    @property
    def traces_path(self) -> Path:
        return self.root / "traces" / "actual_execution.jsonl"

    @property
    def reports_dir(self) -> Path:
        return self.root / "reports"

    @property
    def allowed_write_dirs(self) -> list[Path]:
        return [self.data_dir, self.root / "traces", self.reports_dir]

    def secrets(self) -> list[str]:
        return [s for s in (self.gemini_key,) if s]

    def ensure_dirs(self) -> None:
        for d in self.allowed_write_dirs:
            d.mkdir(parents=True, exist_ok=True)
