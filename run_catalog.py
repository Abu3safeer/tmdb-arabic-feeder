#!/usr/bin/env python3
"""Catalog batch = plan the next N catalog shows (TMDB match, missing show titles recorded in
state/missing_show_titles.json), then execute the plans strictly (same as catalog_backfill.yml)."""
import argparse
import json
import subprocess
import sys

ap = argparse.ArgumentParser()
ap.add_argument("--max-shows", default="20")
ap.add_argument("--max-episodes", default="0")
ap.add_argument("--min-delay", default="3")
ap.add_argument("--max-delay", default="3")
ap.add_argument("--dry-run", action="store_true")
a = ap.parse_args()
subprocess.run([sys.executable, "build_plan.py", "--catalog", "--max-shows", a.max_shows], check=True)
prog = json.load(open("state/catalog_progress.json"))["planned"]
plans = [v["plan"] for v in prog.values() if v.get("status") == "planned" and v.get("to_fill")]
if not plans:
    sys.exit(0)
cmd = [sys.executable, "run_plan.py", *plans, "--min-delay", a.min_delay, "--max-delay", a.max_delay,
       "--max-episodes", a.max_episodes]
if a.dry_run:
    cmd.append("--dry-run")
sys.exit(subprocess.run(cmd).returncode)
