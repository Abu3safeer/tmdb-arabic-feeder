#!/usr/bin/env python3
"""Read ahead the Netflix shows that the GitHub runners cannot see completely.

The feeder marks such shows "not_here" (state branch). This program runs where Netflix answers completely,
reads their text in every language and puts it on the branch netflix-text, where the workers pick it up.
Only a window of shows is kept there; finished ones are removed. Nothing is written to TMDB from here.

  python read_netflix_text.py            one round
  python read_netflix_text.py --loop     a round every 10 minutes (needs GITHUB_TOKEN)
"""
import argparse
import json
import logging
import os
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor

from _common import ROOT, setup_logging
from core import mlstate as st, multilang as ml
from core.langs import EN
from core.state import load_json
from run_all_languages import popularity
from sources.netflix import NetflixClient, NetflixSource

log = logging.getLogger("sync")
KEEP = ("partial", "error", "waiting")  # still needs its text
AUTH = ["-c", "credential.helper=", "-c", "credential.helper=!f() { echo username=x-access-token; echo password=$GITHUB_TOKEN; }; f"]


def hidden(r):
    """The runners cannot see this show (older records call that no_episodes)."""
    return r["status"] == "not_here" or (r["status"] == "no_episodes" and r.get("rules", 1) < 3)


def git(*a, **kw):
    return subprocess.run(["git", "-C", ROOT, *AUTH, *a], capture_output=True, timeout=300, **kw)


def records():
    """Newest record of every show, with what the running workers saved so far."""
    if git("fetch", "-q", "--depth", "1", "origin", "+%s:refs/remotes/origin/%s" % (st.BRANCH, st.BRANCH)).returncode:
        raise RuntimeError("state branch not reachable")
    ref, out = "refs/remotes/origin/" + st.BRANCH, {}
    names = git("ls-tree", "-r", "--name-only", ref, text=True).stdout.split()
    for f in ["shows.jsonl"] + [n for n in names if n.startswith("w/")]:
        for ln in git("show", "%s:%s" % (ref, f)).stdout.decode("utf-8").splitlines():
            r = json.loads(ln)
            if r["id"] not in out or (r.get("checked_at") or "") >= (out[r["id"]].get("checked_at") or ""):
                out[r["id"]] = r
    return out


def publish(folder):
    """Replace the branch with one commit of the folder, so its history never grows."""
    env = dict(os.environ, GIT_INDEX_FILE=os.path.join(tempfile.mkdtemp(), "index"))
    gd = git("rev-parse", "--absolute-git-dir", text=True).stdout.strip()

    def run(*a):
        r = subprocess.run(["git", "--git-dir", gd, "--work-tree", folder, *a], cwd=folder, env=env, capture_output=True, text=True, timeout=300)
        if r.returncode:
            raise RuntimeError("git %s: %s" % (a[0], r.stderr[-200:]))
        return r.stdout.strip()

    run("add", "-A", "-f", ".")
    tree = run("write-tree")
    commit = run("-c", "user.name=tmdb-arabic-feeder", "-c", "user.email=noreply@users.noreply.github.com",
                 "commit-tree", tree, "-m", "text: read ahead [skip ci]")
    r = git("push", "-q", "-f", "origin", "%s:refs/heads/%s" % (commit, st.TEXT_BRANCH), text=True)
    if r.returncode:
        raise RuntimeError("push failed: " + r.stderr[-200:])


def round_(folder, window, batch):
    recs = records()
    nfdir = os.path.join(folder, "nf")
    os.makedirs(nfdir, exist_ok=True)
    have = {f.split(".")[0] for f in os.listdir(nfdir) if f.endswith(".json.gz")}
    changed = 0
    for sid in sorted(have):
        r = recs.get("netflix:" + sid)
        if r and r["status"] not in KEEP and not hidden(r):
            os.remove(os.path.join(nfdir, sid + ".json.gz"))
            have.discard(sid)
            changed += 1
    pop = popularity()
    want = [k.split(":")[1] for k, r in recs.items() if k.startswith("netflix:") and k.split(":")[1] not in have and hidden(r)]
    want.sort(key=lambda s: -pop.get("netflix:" + s, 0))
    log.info("read ahead: %d shows ready, %d more wanted", len(have), len(want))
    catalog = load_json(os.path.join(ROOT, "state", "netflix_catalog.json"), {}).get("shows") or {}
    src = NetflixSource(locale=EN, client=NetflixClient())
    done = 0
    with ThreadPoolExecutor(6) as pool:
        for sid in want:
            if len(have) >= window or done >= batch:
                break
            try:
                nf = src.show(sid)
                seen = {str(s["video_id"]) for s in (nf or {}).get("seasons") or [] if s.get("episodes")}
                if not seen or {str(s["video_id"]) for s in (catalog.get(sid) or {}).get("seasons") or []} - seen:
                    log.info("%s: not complete here either", sid)
                    continue
                _, raw = ml.read_netflix(pool, src, sid, nf=nf)
            except Exception as e:  # noqa: BLE001
                log.warning("%s could not be read: %s", sid, repr(e)[:200])
                continue
            with open(os.path.join(nfdir, sid + ".json.gz"), "wb") as f:
                f.write(st.pack_text(nf, raw))
            have.add(sid)
            done += 1
            log.info("%s read: %d languages asked, %d seasons", sid, len(raw), len(nf["seasons"]))
    if changed or done:
        publish(folder)
        log.info("published: %d shows ready (%d new, %d finished)", len(have), done, changed)
    return done


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--folder", default=os.path.join(ROOT, "netflix-text"), help="local copy of the branch")
    ap.add_argument("--window", type=int, default=80)
    ap.add_argument("--batch", type=int, default=10, help="shows per published round")
    ap.add_argument("--loop", action="store_true")
    a = ap.parse_args()
    setup_logging()
    while True:
        done = 0
        try:
            done = round_(a.folder, a.window, a.batch)
        except Exception as e:  # noqa: BLE001
            log.warning("round failed, tried again later: %s", repr(e)[:300])
        if not a.loop:
            return
        time.sleep(5 if done >= a.batch else 600)


if __name__ == "__main__":
    main()
