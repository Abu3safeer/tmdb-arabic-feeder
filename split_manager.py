#!/usr/bin/env python3
"""Give idle GitHub Actions slots to Netflix work (one run at a time: see split_manager.yml concurrency).

  python split_manager.py [--max-workers 18] [--dry-run] [--init]

1. free = max workers - feeder workers running or queued;
2. start the missing parts of state/netflix_split.json whose shard already handed them over;
3. still free: re-balance the shard with the heaviest part over one more worker (the running workers of that
   shard notice it at their next checkpoint, save, and chain; core/split.py keeps them from overlapping).
--init: write the first split (2 parts for every shard) and stop.
"""
import argparse
import json
import logging
import os
import re
import subprocess
from datetime import datetime, timezone

from _common import ROOT, setup_logging
from core import gitsync, shards as sh, split
from core.queue_runner import HARD_STOPS
from core.state import load_json, save_json

log = logging.getLogger("sync")
REPO = os.environ.get("GITHUB_REPOSITORY", "Abu3safeer/tmdb-arabic-feeder")
WORKFLOW = "run_shard_worker.yml"
MIN_GAIN, MIN_LOAD, COOLDOWN = 60, 150, 900


def gh(*args):
    r = subprocess.run(["gh", *args], capture_output=True, text=True)
    if r.returncode != 0:
        raise SystemExit("gh failed: " + r.stderr[:300])
    return r.stdout


def active_workers():
    """Identities (platform, k, part) of running/queued workers; unknown ones count by run id."""
    runs = [r for r in json.loads(gh("run", "list", "--repo", REPO, "--workflow", WORKFLOW, "--limit", "100",
                                     "--json", "databaseId,status,displayTitle")) if r["status"] != "completed"]
    by_id = {}
    for f in gitsync._git("ls-tree", "--name-only", "origin/main", "state/shards/crunchyroll/",
                          "state/shards/netflix/").stdout.split():
        m = re.search(r"shards/([a-z]+)/w([0-9]+)of([0-9]+)(?:p([0-9]+))?_status[.]json$", f)
        if m:
            by_id[str((split.remote_json(f, {}) or {}).get("run_id"))] = (m.group(1), int(m.group(2)), int(m.group(4) or 0))
    out = set()
    for r in runs:
        m = re.match(r"Shard worker ([a-z]+) ([0-9]+)/([0-9]+) part ([0-9]+)$", r["displayTitle"])
        out.add((m.group(1), int(m.group(2)), int(m.group(4))) if m
                else by_id.get(str(r["databaseId"]), ("?", r["databaseId"], 0)))
    return out


def loads_by_shard(n):
    from build_netflix_plans import crunchyroll_coverage
    import run_netflix_queue as q
    tvs, keys = crunchyroll_coverage()
    keys = set(keys) | set(sh.shard_episodes("crunchyroll"))
    out = {k: {} for k in range(n)}
    for row, items in q.pending(load_json(q.INDEX, {"shows": []}), sh.load_merged("netflix"), tvs, keys):
        out[int(row["tmdb_tv"]) % n][int(row["tmdb_tv"])] = len(items)
    return out


def part_loads(loads, sp):
    tot = [0] * int(sp["parts"])
    for tv, c in loads.items():
        tot[split.part_of(tv, sp)] += c
    return tot


def entry(old, loads, parts):
    """New generation that spreads the pending shows over exactly these part numbers."""
    return {"gen": int(old["gen"]) + 1, "parts": max(parts) + 1,
            "at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "assign": split.balance(loads, parts)[0]}


def save_split(cfg, msg):
    save_json(os.path.join(ROOT, split.SPLIT_REL), cfg)
    os.environ["COMMIT_STATE"] = "1"
    if not gitsync.commit_state(msg, paths=[split.SPLIT_REL]):
        raise SystemExit("could not push the split")


def choose_splits(cfg, loads, n, busy, free, statuses, now=None):
    """Which shards get more workers, given free slots. Returns {k: [part numbers to use]}."""
    now = now or datetime.now(timezone.utc)
    ok = {}
    for k in range(n):
        sp = split.shard_split(cfg, k, n)
        live = sorted(p for (pl, kk, p) in busy if pl == "netflix" and kk == k)
        if not loads[k] or not live:
            continue
        if sp.get("at") and (now - datetime.fromisoformat(sp["at"])).total_seconds() < COOLDOWN:
            continue
        # only when every live worker of the shard runs the code that watches the split
        if any("split_gen" not in (statuses[k].get(p) or {}) for p in live):
            continue
        ok[k] = (live, max(part_loads(loads[k], sp)))
    plan = {}
    for _ in range(free):
        best = max(ok, key=lambda k: ok[k][1], default=None)
        if best is None or ok[best][1] < MIN_LOAD:
            break
        parts, heavy = ok[best]
        parts = sorted(parts + [min(set(range(len(parts) + 1)) - set(parts))])
        new = split.balance(loads[best], parts)[1]
        if heavy - new < MIN_GAIN:
            del ok[best]
            continue
        ok[best] = (parts, new)
        plan[best] = parts
    return plan


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--max-workers", type=int, default=18)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--init", action="store_true")
    a = ap.parse_args()
    setup_logging()
    split.fetch()
    n = int(((load_json(os.path.join(ROOT, "state", "shard_control.json"), {}) or {}).get("active") or {}).get("netflix", 0))
    if n < 2:
        return log.info("no sharded Netflix layout -> nothing to do")
    cfg = load_json(os.path.join(ROOT, split.SPLIT_REL), None) or {"shards": n, "split": {}}
    if int(cfg["shards"]) != n:
        cfg = {"shards": n, "split": {}}
    loads = loads_by_shard(n)
    if a.init:
        if cfg["split"]:
            raise SystemExit("already split")
        cfg["split"] = {str(k): entry(split.NO_SPLIT, loads[k], [0, 1]) for k in range(n)}
        for k in range(n):
            log.info("shard %d: parts %s", k, part_loads(loads[k], cfg["split"][str(k)]))
        return None if a.dry_run else save_split(cfg, "netflix: split every shard into 2 parts")
    busy = active_workers()
    free = max(a.max_workers - len(busy), 0)
    log.info("%d workers active, %d free", len(busy), free)
    statuses = {k: split.shard_statuses(k, n) for k in range(n)}
    start = []
    for k in range(n):
        sp = split.shard_split(cfg, k, n)
        for p, c in enumerate(part_loads(loads[k], sp)):
            st = statuses[k].get(p) or {}
            if not c or ("netflix", k, p) in busy or st.get("stop_reason") in HARD_STOPS:
                continue
            if split.blockers(k, n, p, sp["gen"], statuses[k]):
                log.info("shard %d part %d (%d episodes): not handed over yet", k, p, c)
                continue
            start.append((c, k, p))
    start = [(k, p) for c, k, p in sorted(start, reverse=True)][:free]
    if free > len(start):
        plan = choose_splits(cfg, loads, n, busy | {("netflix", k, p) for k, p in start}, free - len(start), statuses)
        if plan:
            log.info("new split: %s", plan)
            for k, parts in plan.items():
                cfg["split"][str(k)] = entry(split.shard_split(cfg, k, n), loads[k], parts)
                start += [(k, p) for p in parts if ("netflix", k, p) not in busy and (k, p) not in start]
            if not a.dry_run:
                save_split(cfg, "netflix: split %s" % plan)
    for k, p in start[:free]:
        log.info("start shard %d part %d", k, p)
        if not a.dry_run:
            gh("workflow", "run", WORKFLOW, "--repo", REPO, "--ref", "main", "-f", "platform=netflix", "-f", "shard=%d" % k,
               "-f", "shards=%d" % n, "-f", "part=%d" % p, "-f", "auto_chain=true")


if __name__ == "__main__":
    main()
