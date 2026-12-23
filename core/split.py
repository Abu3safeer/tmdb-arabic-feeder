"""Sub-split of a Netflix shard: several workers share one shard without ever sharing a show.

state/netflix_split.json (absent = no split):
  {"shards": 9, "split": {"<k>": {"gen": 1, "parts": 2, "at": "...", "assign": {"<tmdb tv>": 1, ...}}}}
Part p of shard k owns the shows of that shard whose assign value is p (not listed = part 0, the normal
"K of N" worker). Files of part 0 keep their old names; part p>0 writes w<K>of<N>p<P>_*.json only.

Handoff rule (no two workers on the same show): a worker first PUSHES its own status with the split
generation it uses, then re-reads main; it edits only when every other live worker of the same shard shows
the same generation. A status without "split_gen" is a worker that owns the whole shard (generation 0).
Workers re-read the split at every checkpoint and stop + chain when the generation changed.
"""
import json
import logging
import os
import re
import subprocess
import time

from . import gitsync
from .engine import now
from .shards import ROOT, shard_status_rel
from .state import save_json

log = logging.getLogger("sync")
SPLIT_REL = "state/netflix_split.json"
NO_SPLIT = {"gen": 0, "parts": 1, "assign": {}}


def fetch():
    return gitsync._git("fetch", "-q", "origin", "main").returncode == 0


def remote_json(rel, default=None):
    r = gitsync._git("show", "origin/main:" + rel)
    if r.returncode != 0:
        return default
    return json.loads(r.stdout)


def shard_split(cfg, k, n):
    if not cfg or int(cfg.get("shards", 0)) != n:
        return NO_SPLIT
    return (cfg.get("split") or {}).get(str(k)) or NO_SPLIT


def part_of(tv, sp):
    return int((sp.get("assign") or {}).get(str(int(tv)), 0))


def is_final(st):
    s = (st or {}).get("state") or ""
    return s.startswith("stopped_") or s in ("finished", "queue_empty", "dry_run")


def run_completed(run_id):
    """True only when GitHub says that run is over; any doubt counts as still running."""
    try:
        r = subprocess.run(["gh", "api", "repos/%s/actions/runs/%s" % (
            os.environ.get("GITHUB_REPOSITORY", "Abu3safeer/tmdb-arabic-feeder"), int(run_id)), "--jq", ".status"],
            capture_output=True, text=True, timeout=60)
        return r.returncode == 0 and r.stdout.strip() == "completed"
    except Exception as e:  # noqa: BLE001
        log.warning("could not check run %s: %s", run_id, e)
        return False


def shard_statuses(k, n):
    """{part: status on origin/main} of every worker of shard k."""
    names = gitsync._git("ls-tree", "--name-only", "origin/main", "state/shards/netflix/").stdout.split()
    out = {}
    for f in names:
        m = re.search(r"/w%dof%d(?:p([0-9]+))?_status[.]json$" % (k, n), f)
        if m:
            out[int(m.group(1) or 0)] = remote_json(f, {}) or {}
    return out


def blockers(k, n, part, gen, statuses=None, completed=run_completed):
    statuses = shard_statuses(k, n) if statuses is None else statuses
    return [p for p, st in statuses.items() if p != part and st and not is_final(st)
            and int(st.get("split_gen", 0)) != gen and not completed(st.get("run_id") or 0)]


def acquire(k, n, part, max_wait=900, poll=20):
    """Announce this worker and wait until its slice is free. Returns the split entry, or None (do not edit)."""
    rel = shard_status_rel("netflix", k, n, part)
    path = os.path.join(ROOT, rel)
    deadline, announced = time.time() + max_wait, None
    while True:
        if fetch():
            sp = shard_split(remote_json(SPLIT_REL), k, n)
            if part >= int(sp["parts"]):
                log.warning("part %d does not exist in the current split -> exiting", part)
                return None
            if announced != sp["gen"]:
                save_json(path, {"started_at": now(), "shard": "%d/%d" % (k, n), "part": part, "split_gen": sp["gen"],
                                 "run_id": os.environ.get("GITHUB_RUN_ID", "local"), "state": "waiting_handoff"})
                if gitsync.commit_state("netflix: shard %d/%d part %d ready (split %d)" % (k, n, part, sp["gen"]), paths=[rel]):
                    announced = sp["gen"]
                    continue  # re-read main AFTER the announcement is public
            else:
                b = blockers(k, n, part, sp["gen"])
                if not b:
                    # bring every record the other workers saved into this checkout before planning the work
                    r = gitsync._git("pull", "-q", "--rebase", "--autostash", "-X", "theirs", "origin", "main")
                    if r.returncode == 0:
                        return sp
                    gitsync._abort_rebase_keep([rel])
                else:
                    log.info("waiting: part(s) %s of shard %d still use another split", b, k)
        if time.time() > deadline:
            return None
        time.sleep(poll)


def changed(k, n, gen):
    if not fetch():
        return False
    try:
        return shard_split(remote_json(SPLIT_REL), k, n)["gen"] != gen
    except ValueError:
        return False


def balance(loads, parts):
    """loads {tv: episodes}, parts = list of part numbers; returns ({tv: part} without part 0, heaviest part)."""
    tot, assign = {p: 0 for p in parts}, {}
    for tv, c in sorted(loads.items(), key=lambda x: (-x[1], x[0])):
        p = min(parts, key=lambda q: (tot[q], q))
        tot[p] += c
        if p:
            assign[str(tv)] = p
    return assign, max(tot.values())
