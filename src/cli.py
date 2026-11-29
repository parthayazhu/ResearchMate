"""Headless runner: `python src/cli.py --source mock` (good for cron / scheduled monitoring / judges)."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from agent import ResearchAgent, is_due  # noqa: E402
from config import Settings, load_env  # noqa: E402
from library import Library  # noqa: E402


def main() -> int:
    load_env()
    ap = argparse.ArgumentParser(description="Run one ResearchMate monitoring cycle")
    ap.add_argument("--source", choices=["arxiv", "mock"], default=None, help="paper source (default from env)")
    ap.add_argument("--only-if-due", action="store_true", help="skip unless the profile's Daily/Weekly schedule is due")
    ap.add_argument("--seed-demo-profile", action="store_true", help="create the example Optical Fiber profile if none exists")
    args = ap.parse_args()

    s = Settings()
    if args.source:
        s.source = args.source
    lib = Library(s.db_path)
    if args.seed_demo_profile and not lib.get_profile():
        lib.save_profile({"topic": "Optical Fiber Communication",
                          "keywords": ["optical amplifiers", "fiber attenuation", "dispersion"],
                          "category": "Any", "relevance": "Moderately relevant and above", "frequency": "Weekly"})
    if args.only_if_due and not is_due(lib.get_profile(), lib.last_run_time()):
        print("Not due yet - skipping.")
        return 0
    snap = ResearchAgent(s, lib=lib).run(trigger="cli")
    print(json.dumps({k: snap[k] for k in ("run_id", "status", "counters", "brief_path", "warnings", "errors")}, indent=2))
    return 0 if snap["status"] in ("COMPLETED", "COMPLETED_WITH_WARNINGS") else 1


if __name__ == "__main__":
    raise SystemExit(main())
