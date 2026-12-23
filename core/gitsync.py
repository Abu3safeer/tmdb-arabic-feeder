"""Commit state back to the repository (used on GitHub Actions; no-op unless COMMIT_STATE=1).

Concurrency-safe for several runners writing to main at the same time (Crunchyroll + Netflix):
  * each runner stages ONLY its own files (paths=[...]);
  * every git call carries the bot identity (-c user.name/-c user.email). Root cause of the Dec 12 2026
    Crunchyroll stall: the runner had no git identity, so the first "git pull --rebase" after somebody
    else pushed to main could not re-create the commit -> every later push was rejected silently for hours;
  * a stale/half-finished rebase is detected and aborted WITHOUT losing the runner's own files;
  * a rejected push is retried up to 5 times with  git pull --rebase --autostash -X theirs  in between and
    a random 1-4 s jitter; every failure is logged with git's own stderr (never silent).
"""
import glob
import logging
import os
import random
import subprocess
import threading
import time

log = logging.getLogger("sync")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
IDENTITY = ["-c", "user.name=tmdb-arabic-feeder[bot]",
            "-c", "user.email=41898282+github-actions[bot]@users.noreply.github.com"]

# Crunchyroll default; Netflix files are never staged by it.
CRUNCHYROLL_PATHS = ["state", "data/cr_cache", "docs/data.json"]
NETFLIX_PATHS = ["state/netflix_synced.json", "state/netflix_queue_status.json", "docs/netflix_data.json"]
NETFLIX_OWNED = ["state/netflix_*", "docs/netflix_data.json", "plans/netflix", "plans/netflix_index.json"]

_lock = threading.Lock()  # the main loop and the hang watchdog may both commit


def _git(*args):
    return subprocess.run(["git", *IDENTITY, *args], cwd=ROOT, capture_output=True, text=True)


def _err(r):
    return (r.stderr or r.stdout or "").strip().replace("\n", " | ")[:400]


def _own_files(paths):
    out = []
    for p in paths:
        full = os.path.join(ROOT, p)
        if os.path.isdir(full):
            for dirpath, _, files in os.walk(full):
                out.extend(os.path.join(dirpath, f) for f in files)
        else:
            out.extend(glob.glob(full))
    return [f for f in out if os.path.isfile(f) and not f.endswith(".tmp")]


def _rebase_in_progress():
    gd = os.path.join(ROOT, ".git")
    return os.path.isdir(os.path.join(gd, "rebase-merge")) or os.path.isdir(os.path.join(gd, "rebase-apply"))


def _abort_rebase_keep(paths):
    """Abort a half-finished rebase but keep the current content of our own files (reset --hard would
    otherwise roll state/synced.json back to an old commit)."""
    snap = {}
    for f in _own_files(paths):
        with open(f, "rb") as fh:
            snap[f] = fh.read()
    r = _git("rebase", "--abort")
    if r.returncode != 0:
        log.warning("git rebase --abort failed: %s", _err(r))
    for f, data in snap.items():
        os.makedirs(os.path.dirname(f), exist_ok=True)
        with open(f, "wb") as fh:
            fh.write(data)


def commit_state(message, paths=None, retries=5):
    if os.environ.get("COMMIT_STATE") != "1":
        return False
    with _lock:
        return _commit_state(message, paths, retries)


def _commit_state(message, paths, retries):
    own = paths is None
    paths = CRUNCHYROLL_PATHS if own else paths
    if _rebase_in_progress():
        log.warning("found an unfinished rebase -> aborting it (own files kept)")
        _abort_rebase_keep(paths)
    for p in paths:
        if os.path.exists(os.path.join(ROOT, p)):
            _git("add", "--", p)
    if own:  # the Crunchyroll runner never commits Netflix-owned files
        _git("reset", "-q", "--", *NETFLIX_OWNED)
        _git("reset", "-q", "--", "state/shards")  # shard workers own their shard files
    if _git("diff", "--cached", "--quiet").returncode != 0:
        r = _git("commit", "-q", "-m", message + " [skip ci]")
        if r.returncode != 0:
            log.error("git commit failed: %s", _err(r))
            return False
    elif _git("rev-list", "--count", "origin/main..HEAD").stdout.strip() in ("", "0"):
        return False  # nothing new and nothing unpushed
    for attempt in range(1, retries + 1):
        r = _git("push", "-q", "origin", "HEAD:main")
        if r.returncode == 0:
            _git("fetch", "-q", "origin", "main")
            log.info("state committed + pushed: %s", message)
            return True
        log.warning("git push rejected (try %d/%d): %s", attempt, retries, _err(r))
        time.sleep(random.uniform(1, 4))
        r = _git("pull", "-q", "--rebase", "--autostash", "-X", "theirs", "origin", "main")
        if r.returncode != 0:
            log.warning("git pull --rebase failed (try %d/%d): %s -> aborting that rebase", attempt, retries, _err(r))
            _abort_rebase_keep(paths)
    log.error("could not push state commit after %d tries; it stays committed locally and is pushed with the next checkpoint", retries)
    return False
