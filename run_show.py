#!/usr/bin/env python3
"""Backfill one show = build its verified plan, then execute it strictly (same as backfill_show.yml).

  python run_show.py --tmdb-tv 73223 --cr-series GRE50KV36 --name black_clover \
      --canon-map data/canon_maps/black_clover.json [--min-delay 3 --max-delay 3] [--dry-run]
"""
import argparse
import subprocess
import sys

ap = argparse.ArgumentParser()
ap.add_argument("--tmdb-tv", required=True)
ap.add_argument("--cr-series", required=True)
ap.add_argument("--name", required=True)
ap.add_argument("--canon-map", default="")
ap.add_argument("--min-delay", default="3")
ap.add_argument("--max-delay", default="3")
ap.add_argument("--dry-run", action="store_true")
a = ap.parse_args()
b = [sys.executable, "build_plan.py", "--tmdb-tv", a.tmdb_tv, "--cr-series", a.cr_series, "--name", a.name]
if a.canon_map:
    b += ["--canon-map", a.canon_map]
subprocess.run(b, check=True)
r = [sys.executable, "run_plan.py", "plans/%s.json" % a.name, "--min-delay", a.min_delay, "--max-delay", a.max_delay]
if a.dry_run:
    r.append("--dry-run")
sys.exit(subprocess.run(r).returncode)
