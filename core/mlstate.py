"""State of the all-language feeder, kept on its own branch (multilang-state), not on main.

  shows.jsonl     one line per source show: match, languages found, what is left, when to look again
  control.json    TMDB cooldown, catalog refresh times, totals of recent runs
  w/<k>.jsonl     what worker k finished during the current run (merged into shows.jsonl at its end)
  cool/<k>.json   "TMDB asked us to wait until ..." reported by worker k
  login/<k>.json  worker k could not log in; pauses the feeder only when no worker got anything done

TMDB itself is the record of what is filled: every visit compares the source with TMDB again, so losing
or deleting this state costs time, never correctness.
"""
import base64
import glob
import json
import logging
import os
import time
from datetime import datetime, timedelta, timezone

import requests

log = logging.getLogger("sync")
BRANCH = "multilang-state"


def utcnow():
    return datetime.now(timezone.utc)


def iso(dt):
    return dt.isoformat(timespec="seconds")


def after(**kw):
    return iso(utcnow() + timedelta(**kw))


def read_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def write_json(path, data):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1, sort_keys=True)


def read_lines(path):
    try:
        with open(path, encoding="utf-8") as f:
            return [json.loads(ln) for ln in f if ln.strip()]
    except OSError:
        return []


def dump_lines(records):
    return "".join(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n" for r in records)


def merge(state_dir):
    """Fold the worker files into shows.jsonl (newest record of a show wins). Safe to run twice."""
    shows = {r["id"]: r for r in read_lines(os.path.join(state_dir, "shows.jsonl"))}
    for f in sorted(glob.glob(os.path.join(state_dir, "w", "*.jsonl"))):
        for r in read_lines(f):
            old = shows.get(r["id"])
            if not old or (r.get("checked_at") or "") >= (old.get("checked_at") or ""):
                shows[r["id"]] = r
    control = read_json(os.path.join(state_dir, "control.json"), {})
    for f in glob.glob(os.path.join(state_dir, "cool", "*.json")):
        c = read_json(f, {})
        if (c.get("until") or "") > (control.get("cooldown_until") or ""):
            control.update(cooldown_until=c["until"], cooldown_reason=c.get("reason"))
    return shows, control


def save_merged(state_dir, shows, control):
    os.makedirs(state_dir, exist_ok=True)
    with open(os.path.join(state_dir, "shows.jsonl"), "w", encoding="utf-8") as f:
        f.write(dump_lines(shows[k] for k in sorted(shows)))
    write_json(os.path.join(state_dir, "control.json"), control)
    for f in glob.glob(os.path.join(state_dir, "w", "*")) + glob.glob(os.path.join(state_dir, "cool", "*")) \
            + glob.glob(os.path.join(state_dir, "login", "*")):
        os.remove(f)


class Remote:
    """Lets a running worker save its own small file on the state branch (GitHub contents API).

    One file per worker, so workers never conflict on content; a moved branch only needs a retry."""

    def __init__(self, repo=None, token=None):
        self.repo = repo or os.environ.get("GITHUB_REPOSITORY", "")
        self.token = token or os.environ.get("GH_TOKEN", "")
        self.enabled = bool(self.repo and self.token) and os.environ.get("COMMIT_STATE") == "1"
        self.sha = {}

    def _call(self, method, path, **kw):
        return requests.request(method, "https://api.github.com/repos/%s/contents/%s" % (self.repo, path), timeout=30,
                                headers={"Authorization": "Bearer " + self.token, "Accept": "application/vnd.github+json"}, **kw)

    def put(self, path, text, message):
        if not self.enabled:
            return False
        for attempt in range(8):
            body = {"message": message + " [skip ci]", "branch": BRANCH, "content": base64.b64encode(text.encode()).decode()}
            if path in self.sha:
                body["sha"] = self.sha[path]
            try:
                r = self._call("PUT", path, json=body)
                if r.status_code in (200, 201):
                    self.sha[path] = r.json()["content"]["sha"]
                    return True
                if r.status_code in (409, 422):  # branch moved, or the file exists from an earlier attempt
                    g = self._call("GET", path, params={"ref": BRANCH})
                    if g.status_code == 200:
                        self.sha[path] = g.json()["sha"]
                    else:
                        self.sha.pop(path, None)
                log.info("state save try %d: HTTP %s", attempt + 1, r.status_code)
            except requests.RequestException as e:
                log.info("state save try %d: %s", attempt + 1, repr(e)[:120])
            time.sleep(1.5 * (attempt + 1))
        log.warning("state was not saved this time; the next save retries it")
        return False

    def cooldown_reported(self):
        """True when any worker of this run reported that TMDB asked us to wait."""
        if not self.enabled:
            return False
        try:
            r = self._call("GET", "cool", params={"ref": BRANCH})
            return r.status_code == 200 and bool(r.json())
        except requests.RequestException:
            return False
