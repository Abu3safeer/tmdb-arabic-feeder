"""Commit state/ back to the repository (used on GitHub Actions; no-op unless COMMIT_STATE=1)."""
import logging
import os
import subprocess

log = logging.getLogger("sync")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _git(*args):
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True)


def commit_state(message):
    if os.environ.get("COMMIT_STATE") != "1":
        return False
    _git("add", "state", "data/cr_cache")
    if os.path.exists(os.path.join(ROOT, "docs", "data.json")):
        _git("add", "docs/data.json")
    if _git("diff", "--cached", "--quiet").returncode == 0:
        return False
    _git("-c", "user.name=tmdb-arabic-feeder[bot]", "-c", "user.email=41898282+github-actions[bot]@users.noreply.github.com",
         "commit", "-q", "-m", message + " [skip ci]")
    for _ in range(3):
        if _git("push", "-q", "origin", "HEAD:main").returncode == 0:
            log.info("state committed: %s", message)
            return True
        _git("pull", "-q", "--rebase", "-X", "theirs", "origin", "main")
    log.warning("could not push state commit (will retry at the end of the run)")
    return False
