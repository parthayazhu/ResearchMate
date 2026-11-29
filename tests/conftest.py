import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from config import Settings  # noqa: E402
from library import Library  # noqa: E402

PROFILE = {
    "topic": "Optical Fiber Communication",
    "keywords": ["optical amplifiers", "fiber attenuation", "dispersion"],
    "category": "Any",
    "relevance": "Moderately relevant and above",
    "frequency": "Weekly",
}


@pytest.fixture
def settings(tmp_path):
    s = Settings(root=tmp_path, gemini_key="", source="mock", max_papers=8, max_retries=3, timeout=2.0, backoff=0.01)
    s.ensure_dirs()
    return s


@pytest.fixture
def lib(settings):
    lib = Library(settings.db_path)
    lib.save_profile(PROFILE)
    return lib
