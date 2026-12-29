"""State of the all-language feeder, kept on its own branch (multilang-state), not on main.

  shows.jsonl     one line per source show: match, languages found, what is left, when to look again
  control.json    TMDB cooldown, catalog refresh times, totals of recent runs
  w/<k>.jsonl     what worker k finished during the current run (merged into shows.jsonl at its end)
  metrics/<k>.json worker statistics, combined into control.json "stretches" by finish
  cool/<k>.json   "TMDB asked us to wait until ..." reported by worker k
  (branch netflix-text) nf/<id>.json.gz: see TEXT_BRANCH
  (branch watcher-text) wt/<tmdb id>.json.gz: see WATCHER_BRANCH
  login/<k>.json  worker k could not log in; pauses the feeder only when no worker got anything done

TMDB itself is the record of what is filled: every visit compares the source with TMDB again, so losing
or deleting this state costs time, never correctness.
"""
import base64
import glob
import gzip
import json
import logging
import os
import subprocess
import time
from datetime import datetime, timedelta, timezone

import requests

log = logging.getLogger("sync")
BRANCH = "multilang-state"
TEXT_BRANCH = "netflix-text"  # text of Netflix shows the runners cannot read, put there by read_netflix_text.py
WATCHER_BRANCH = "watcher-text"  # verified text of Watcher-Data, put there by build_watcher_text.py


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


def pack_text(nf, raw):
    return gzip.compress(json.dumps({"nf": nf, "raw": raw}, ensure_ascii=False).encode(), mtime=0)


def unpack_text(data):
    d = json.loads(gzip.decompress(data))
    return d["nf"], {loc: {int(i) if i.isdigit() else i: tuple(v) for i, v in items.items()} for loc, items in d["raw"].items()}


def text_ready():
    """Netflix ids whose text was read ahead (empty when the branch does not exist)."""
    try:
        if subprocess.run(["git", "fetch", "-q", "--depth", "1", "origin", TEXT_BRANCH], capture_output=True, timeout=120).returncode:
            return set()
        out = subprocess.run(["git", "ls-tree", "-r", "--name-only", "FETCH_HEAD", "nf/"], capture_output=True, text=True, timeout=60).stdout
        return {os.path.basename(f).split(".")[0] for f in out.split()}
    except (OSError, subprocess.SubprocessError):
        return set()


def watcher_ready():
    """(shows with verified Watcher-Data text, verified Netflix shows the catalog does not have); empty without the branch."""
    try:
        if subprocess.run(["git", "fetch", "-q", "--depth", "1", "origin", WATCHER_BRANCH], capture_output=True, timeout=300).returncode:
            return {}, {}
        got = [subprocess.run(["git", "show", "FETCH_HEAD:" + f], capture_output=True, timeout=60) for f in ("index.json", "new_netflix.json")]
        return json.loads(got[0].stdout)["shows"], json.loads(got[1].stdout or b"{}")
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as e:
        log.warning("Watcher-Data index not usable, the other sources go on: %s", repr(e)[:200])
        return {}, {}


def watcher_movies_ready():
    """Movies with verified Watcher-Data / Shahid-index text from movies_index.json; empty if not present."""
    try:
        if subprocess.run(["git", "fetch", "-q", "--depth", "1", "origin", WATCHER_BRANCH], capture_output=True, timeout=300).returncode:
            return {}
        got = subprocess.run(["git", "show", "FETCH_HEAD:movies_index.json"], capture_output=True, timeout=60)
        if got.returncode != 0 or not got.stdout:
            return {}
        return json.loads(got.stdout).get("movies") or {}
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as e:
        log.warning("Watcher-Data movies index not usable: %s", repr(e)[:200])
        return {}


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

    def netflix_text(self, sid):
        """(show, {locale: {id: (title, overview)}}) read ahead for the runners, or None."""
        return self._prepared(TEXT_BRANCH, "nf/%s.json.gz" % sid, unpack_text)

    def watcher_text(self, tv):
        """The verified payload of one TMDB show (see core/watcher.py merge_shows), or None."""
        return self._prepared(WATCHER_BRANCH, "wt/%s.json.gz" % tv, lambda data: json.loads(gzip.decompress(data)))

    def watcher_movie_text(self, movie_id):
        """The verified payload of one TMDB movie (see core/movies.py merge_movies), or None."""
        return self._prepared(WATCHER_BRANCH, "wm/%s.json.gz" % movie_id, lambda data: json.loads(gzip.decompress(data)))

    def _prepared(self, branch, path, unpack):
        if not (self.repo and self.token):
            return None
        try:
            r = requests.get("https://api.github.com/repos/%s/contents/%s" % (self.repo, path), timeout=60, params={"ref": branch},
                             headers={"Authorization": "Bearer " + self.token, "Accept": "application/vnd.github.raw+json"})
            return unpack(r.content) if r.status_code == 200 else None
        except (requests.RequestException, OSError, EOFError, ValueError, KeyError) as e:
            log.info("%s of %s not usable: %s", path, branch, repr(e)[:120])
            return None

    def cooldown_reported(self):
        """True when any worker of this run reported that TMDB asked us to wait."""
        if not self.enabled:
            return False
        try:
            r = self._call("GET", "cool", params={"ref": BRANCH})
            return r.status_code == 200 and bool(r.json())
        except requests.RequestException:
            return False
