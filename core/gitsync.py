"""Commit state back to the repository (used on GitHub Actions; no-op unless COMMIT_STATE=1).

Concurrency-safe for several runners writing to main at the same time (Crunchyroll + Netflix):
each runner stages ONLY its own files (paths=[...]), and a rejected push (another runner pushed in
the same second) is retried up to 5 times with  git pull --rebase --autostash  in between. The two
runners never write the same files, so the rebase never conflicts.
"""
import logging
import os
import random
import subprocess
import time

log = logging.getLogger("sync")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Crunchyroll default (unchanged behaviour); Netflix files are never staged by it.
CRUNCHYROLL_PATHS = ["state", "data/cr_cache", "docs/data.json"]
NETFLIX_PATHS = ["state/netflix_synced.json", "state/netflix_queue_status.json", "docs/netflix_data.json"]
NETFLIX_OWNED = ["state/netflix_*", "docs/netflix_data.json", "plans/netflix", "plans/netflix_index.json"]


def _git(*args):
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True)


def commit_state(message, paths=None, retries=5):
    if os.environ.get("COMMIT_STATE") != "1":
        return False
    own = paths is None
    paths = CRUNCHYROLL_PATHS if own else paths
    for p in paths:
        if os.path.exists(os.path.join(ROOT, p)):
            _git("add", "--", p)
    if own:  # the Crunchyroll runner never commits Netflix-owned files
        _git("reset", "-q", "--", *NETFLIX_OWNED)
    if _git("diff", "--cached", "--quiet").returncode == 0:
        return False
    _git("-c", "user.name=tmdb-arabic-feeder[bot]", "-c", "user.email=41898282+github-actions[bot]@users.noreply.github.com",
         "commit", "-q", "-m", message + " [skip ci]")
    for attempt in range(retries):
        if _git("push", "-q", "origin", "HEAD:main").returncode == 0:
            log.info("state committed: %s", message)
            return True
        time.sleep(1 + random.random() * 2 * (attempt + 1))
        r = _git("pull", "-q", "--rebase", "--autostash", "-X", "theirs", "origin", "main")
        if r.returncode != 0:
            log.warning("pull --rebase failed (%s); aborting rebase and retrying", r.stderr.strip()[:200])
            _git("rebase", "--abort")
    log.warning("could not push state commit after %d tries (will retry later)", retries)
    return False
