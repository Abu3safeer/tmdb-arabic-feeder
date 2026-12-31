#!/usr/bin/env python3
"""Fill TMDB show and episode titles/overviews in every language Crunchyroll, Netflix and Watcher-Data provide.

  python run_all_languages.py plan   --state DIR --workers 16 --out queue   choose shows for this run
  python run_all_languages.py work   --queue queue/3.json --worker 3        one worker (browser)
  python run_all_languages.py finish --state DIR                            merge, decide what is next
  python run_all_languages.py look   --only crunchyroll:GEXH3W29Z           read-only report

See README ("All languages") for the rules and the unattended operation.
"""
import argparse
import glob
import json
import logging
import os
import subprocess
import threading
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from concurrent.futures import ThreadPoolExecutor

from _common import ROOT, setup_logging
from core import langs, mlstate as st, movies, multilang as ml, pacing, tmdb_web, watcher
from core.engine import BrowserSession, Editor, Stop, start_watchdog, tmdb_regular_episodes
from core.queue_runner import write_outputs
from core.state import load_json
from core.tmdb_api import TMDB

log = logging.getLogger("sync")
CONFIG = os.path.join(ROOT, "config", "all_languages.json")
GIVE_UP = 3            # failures of one field set before it is left for the long recheck
SAVE_EVERY = 300       # seconds between state saves
PARTIAL_OK = 6         # visits before a Netflix show is accepted without the seasons a runner never sees
MOVIE_EDIT_FIX = 4     # records written from this version on were saved through the fixed movie edit page
RULES = 3              # version of the reading rules a record was made with
NETFLIX_SHARE = 3      # every third show of a run is a Netflix one: most languages exist only there
WATCHER_SHARE = 3      # two of three shows of a run come from Watcher-Data while it has any left
MOVIE_SHARE = 2        # interleave due movies alongside TV shows so Arabic movie gaps get fed quickly
API_LAG = 10 * 3600    # TMDB's API keeps showing the old translations of an episode for up to ~8 hours
_tl = threading.local()
POST_SUBMIT_WAIT = 2.5


def tmdb():
    if not hasattr(_tl, "t"):
        _tl.t = TMDB(os.environ.get("TMDB_API_KEY", ""), pause=0.05)
    return _tl.t


# ------------------------------------------------------------------ plan
def crunchyroll_series(state_dir, control):
    """Known series + new ones from Crunchyroll's own catalog (refreshed daily)."""
    path = os.path.join(state_dir, "crunchyroll_new.json")
    base = {s["id"]: s for s in load_json(os.path.join(ROOT, "data", "cr_series_catalog.json"), {}).get("series") or []}
    new = st.read_json(path, {})
    if (control.get("crunchyroll_catalog_at") or "") < st.after(hours=-24):
        try:
            import build_all_crunchyroll_plans as cr
            start = 0
            while True:
                d = cr.cr().get("/content/v2/discover/browse", type="series", sort_by="newly_added", n=100, start=start, locale=langs.EN)
                rows = d.get("data") or []
                for s in rows:
                    if s["id"] not in base:
                        new[s["id"]] = {"id": s["id"], "title": s.get("title") or "", "slug": s.get("slug_title") or "",
                                        "series_launch_year": (s.get("series_metadata") or {}).get("series_launch_year")}
                start += 100
                if len(rows) < 100:
                    break
            st.write_json(path, new)
            control["crunchyroll_catalog_at"] = st.iso(st.utcnow())
            log.info("Crunchyroll catalog: %d known + %d newer series", len(base), len(new))
        except Exception as e:  # noqa: BLE001  (the known catalog still works)
            log.warning("Crunchyroll catalog refresh failed: %s", repr(e)[:200])
    return dict(new, **base)


def fresh_series():
    """{series id: newest release time} of the latest episodes on Crunchyroll."""
    out = {}
    try:
        import build_all_crunchyroll_plans as cr
        from sources.crunchyroll import extract_items
        for page in range(4):
            d = cr.cr().get("/content/v2/discover/browse", type="episode", sort_by="newly_added", n=100, start=page * 100, locale=langs.EN)
            for e in extract_items(d):
                if e["series_id"] and e["release"] and e["release"] <= st.iso(st.utcnow()):
                    out[e["series_id"]] = max(out.get(e["series_id"], ""), e["release"])
    except Exception as e:  # noqa: BLE001
        log.warning("newest Crunchyroll episodes not available: %s", repr(e)[:200])
    return out


def popularity():
    pop = {}
    for src, name, key in (("crunchyroll", "crunchyroll_index.json", "cr_series_id"), ("netflix", "netflix_index.json", "netflix_id")):
        for row in load_json(os.path.join(ROOT, "plans", name), {}).get("shows") or []:
            if row.get(key):
                pop["%s:%s" % (src, row[key])] = row.get("tmdb_popularity") or 0
    return pop


def watcher_queue(index, shows, now, busy=()):
    """Shows with verified Watcher-Data text: new ones, changed text, and those whose next visit is due.
    A TMDB show another source works on in this run (busy) waits, so two workers never edit the same show."""
    out = []
    for tv, info in index.items():
        key = "watcher:%s" % tv
        rec = shows.get(key) or {}
        if info.get("missing") == {} or int(tv) in busy:
            continue
        changed = bool(rec) and rec.get("digest") != info["digest"]
        if rec and not changed and (rec.get("next_check") or "") > now:
            continue
        rank = 1 if rec.get("status") == "partial" else 2 if not rec or changed or rec.get("status") == "error" else 3
        out.append(((rank, -(info.get("popularity") or 0), key),
                    {"id": key, "source": "watcher", "sid": str(tv), "info": {"tv": int(tv), "digest": info["digest"]}, "rec": rec}))
    return [x[1] for x in sorted(out, key=lambda x: x[0])]


def watcher_movie_queue(index, shows, now):
    """Movies with verified Watcher-Data / Shahid-index text, prioritizing Arabic missing fields first."""
    out = []
    for mid, info in (index or {}).items():
        key = "movie:%s" % mid
        rec = shows.get(key) or {}
        missing = info.get("missing") or {}
        if not missing:
            continue
        changed = bool(rec) and rec.get("digest") != info.get("digest")
        # Until Dec 30 the movie edit URL pointed at a tab movies do not have (HTTP 404), so every movie
        # save failed. Movies checked before that fix get one more turn now instead of waiting days.
        retry_404 = bool(rec) and rec.get("rules", 1) < MOVIE_EDIT_FIX and bool(rec.get("failed"))
        if rec and not changed and not retry_404 and (rec.get("next_check") or "") > now:
            continue
        rank = 1 if rec.get("status") == "partial" else 2 if not rec or changed or rec.get("status") == "error" else 3
        no_ar = 0 if "ar-SA" in missing else 1
        out.append(((rank, no_ar, -(info.get("popularity") or 0), key),
                    {"id": key, "source": "movie", "sid": str(mid), "info": {"movie": int(mid), "digest": info.get("digest")}, "rec": rec}))
    return [x[1] for x in sorted(out, key=lambda x: x[0])]


def mix(queue, extra, share=WATCHER_SHARE):
    """Both lists keep their order; every group of `share` shows has one from the older sources."""
    out, queue, extra = [], list(queue), list(extra)
    while queue and extra:
        out += queue[:1] + extra[:share - 1]
        queue, extra = queue[1:], extra[share - 1:]
    return out + queue + extra


def build_queue(cr_series, nf_shows, shows, fresh, pop, now, text=()):
    """Due shows in order: new episodes, started shows, new shows, popular first. Both sources advance side by
    side; a Netflix show that Crunchyroll also has still waits for Crunchyroll (see Worker.read)."""
    queue = []
    for src, items in (("crunchyroll", cr_series), ("netflix", nf_shows)):
        for sid, info in items.items():
            key = "%s:%s" % (src, sid)
            rec = shows.get(key) or {}
            newer = src == "crunchyroll" and rec and fresh.get(sid, "") > (rec.get("checked_at") or "")
            old_rules = rec.get("status") == "done" and rec.get("rules", 1) < 2  # titles without overviews were left out
            # "no_episodes" used to include shows Netflix only hides from some runners
            reopen = src == "netflix" and (rec.get("status") == "not_here" and sid in text or
                                           rec.get("status") == "no_episodes" and rec.get("rules", 1) < 3)
            if rec and not newer and not old_rules and not reopen and (rec.get("next_check") or "") > now:
                continue
            if newer or (rec.get("status") == "done" and rec.get("airing")):
                rank = 0
            elif rec.get("status") == "partial" or (rec.get("status") in ("error", "not_here") and rec.get("filled")) \
                    or (rec.get("status") == "not_here" and sid in text):
                rank = 1
            elif not rec or old_rules or reopen or rec.get("status") == "error":  # never read so far: its turn is with the new shows
                rank = 2
            else:
                rank = 3
            queue.append(((rank, src != "crunchyroll", -(pop.get(key) or rec.get("popularity") or 0), key),
                          {"id": key, "source": src, "sid": sid, "info": info, "rec": rec}))
    queue.sort(key=lambda q: q[0])
    cr, nf = ([q[1] for q in queue if (q[1]["source"] == "netflix") == x] for x in (False, True))
    out = []
    while cr and nf:
        out += cr[:NETFLIX_SHARE - 1] + nf[:1]
        cr, nf = cr[NETFLIX_SHARE - 1:], nf[1:]
    return out + cr + nf


def split(queue, workers, per_worker):
    """Deal the shows out like cards. Shows of one source id are never given to two workers."""
    lots = [[] for _ in range(max(1, min(workers, len(queue))))]
    for i, item in enumerate(queue[:workers * per_worker]):
        lots[i % len(lots)].append(item)
    return [x for x in lots if x]


COOLDOWN_WAIT_MAX = 5 * 3600   # seconds one plan job may sleep for a TMDB cooldown (the job may run 6 hours)


def cooldown_left(control):
    """Seconds until the TMDB cooldown ends (0 when there is none)."""
    until = control.get("cooldown_until") or ""
    try:
        end = datetime.fromisoformat(until)
    except ValueError:
        return 0
    if end.tzinfo is None:
        end = end.replace(tzinfo=timezone.utc)
    return max(0.0, (end - st.utcnow()).total_seconds())


def reload_state(state_dir):
    """Read the state branch again (it may have changed while this job waited)."""
    if os.environ.get("GITHUB_ACTIONS") == "true":
        subprocess.run(["bash", os.path.join(ROOT, "scripts", "state_branch.sh"), "pull", state_dir], check=False)


def cmd_plan(a):
    shows, control = st.merge(a.state)
    left = cooldown_left(control)
    if left > 0:
        # GitHub's schedule is often late or skipped, so do not leave the restart to it:
        # the run that finish starts right after a cooldown waits here until TMDB allows work again.
        chunk = min(left, COOLDOWN_WAIT_MAX)
        log.info("cooldown until %s (%s): waiting %.0f s for it to end", control["cooldown_until"],
                 control.get("cooldown_reason"), chunk)
        time.sleep(chunk + 5)
        reload_state(a.state)
        shows, control = st.merge(a.state)
        left = cooldown_left(control)
    if left > 0:
        log.info("cooldown still until %s: this run stops and the next one keeps waiting", control["cooldown_until"])
        st.save_merged(a.state, shows, control)
        return write_outputs(workers="[]", count=0, again="true")
    now = st.iso(st.utcnow())
    cfg = load_json(CONFIG, {})
    cr_series = crunchyroll_series(a.state, control)
    nf_shows = load_json(os.path.join(ROOT, "state", "netflix_catalog.json"), {}).get("shows") or {}
    nf_small = {k: dict({x: v.get(x) for x in ("show_id", "name_en", "wikidata_tmdb_tv")},
                        season_ids=[s["video_id"] for s in v.get("seasons") or []]) for k, v in nf_shows.items()}
    cr_small = {k: {x: v.get(x) for x in ("id", "title", "slug", "series_launch_year")} for k, v in cr_series.items()}
    ready, new_netflix = st.watcher_ready()
    for sid, v in new_netflix.items():  # verified season by season; read from Netflix itself, in all its languages
        if not v.get("season_ids"):
            continue  # without them a runner cannot tell whether it sees the whole show
        nf_small.setdefault(sid, {"show_id": sid, "name_en": v["name_en"], "wikidata_tmdb_tv": [v["tv"]],
                                  "season_ids": v["season_ids"], "only_seasons": v["seasons"]})
    movie_ready = st.watcher_movies_ready()
    queue = build_queue(cr_small, nf_small, shows, fresh_series(), popularity(), now, st.text_ready())
    busy = {q["rec"].get("tv") for q in queue}
    queue = mix(queue, watcher_queue(ready, shows, now, busy))
    queue = mix(queue, watcher_movie_queue(movie_ready, shows, now), share=MOVIE_SHARE)
    if a.only:
        only = a.only.split(",")
        queue = [q for q in queue if q["id"] in only]
    control["totals"] = {
        "shows": len(cr_series) + len(nf_small) + sum(v.get("missing") != {} for v in ready.values()),
        "movies": sum(bool(v.get("missing")) for v in movie_ready.values()),
    }
    st.save_merged(a.state, shows, control)
    # TMDB shows that belong to Crunchyroll first: Netflix waits until Crunchyroll's text is in.
    cr_tv = {}
    for r in shows.values():
        if r.get("source") == "crunchyroll" and r.get("tv"):
            read = r.get("status") == "done" or r.get("errors", 0) >= 3
            cr_tv[str(r["tv"])] = "done" if read and cr_tv.get(str(r["tv"]), "done") == "done" else "waiting"
    known = {}
    for sid, r in (load_json(os.path.join(ROOT, "state", "plan_build_progress.json"), {}).get("series") or {}).items():
        if r.get("tmdb_tv"):
            known[sid] = r["tmdb_tv"]
            cr_tv.setdefault(str(r["tmdb_tv"]), "waiting")
    for q in queue:
        if q["source"] == "crunchyroll" and q["sid"] in known:
            q["info"]["tv"] = known[q["sid"]]
    chosen = None
    if not a.only:
        try:
            chosen = pacing.choose(control)
            st.save_merged(a.state, shows, control)
        except Exception as e:  # noqa: BLE001  (a broken rotation must not stop the feeder)
            log.warning("pacing rotation failed, using the current setting: %s", repr(e)[:200])
            chosen = pacing.profile("A")
    workers = chosen["workers"] if chosen else a.workers
    lots = split(queue, workers, 120)  # enough work for the longer worker window
    os.makedirs(a.out, exist_ok=True)
    for k, lot in enumerate(lots):
        item = {"shows": lot, "crunchyroll_tv": cr_tv, "config": cfg}
        if chosen:
            item["pacing"] = chosen
        st.write_json(os.path.join(a.out, "%d.json" % k), item)
    log.info("due shows: %d, given out now: %d, workers: %d", len(queue), sum(map(len, lots)), len(lots))
    if chosen:
        log.info("PACING %s", json.dumps(dict(chosen, rotation=control.get("pacing_rotation")), ensure_ascii=False, sort_keys=True))
    extra = {}
    if chosen:
        extra = {"min_delay": chosen["min_delay"], "max_delay": chosen["max_delay"],
                 "post_submit_wait": chosen["post_submit_wait"], "profile": chosen["name"]}
    write_outputs(workers=json.dumps(list(range(len(lots)))), count=len(queue), **extra)


# ------------------------------------------------------------------ work
class LanguageEditor(Editor):
    """Editor for any language. The live edit form is read right before each save (tmdb_web._apply_at):
    a field that has text by then is left alone. TMDB's API is not asked again, its answers may be hours old."""

    def _apply(self, tv_id, p):
        if p.get("movie"):
            return tmdb_web.apply_movie_edit(self.ctx, tv_id, p["fields"], self.lang)
        if p.get("show"):
            return tmdb_web.apply_show_edit(self.ctx, tv_id, p["fields"], self.lang)
        return super()._apply(tv_id, p)


def recent_only(saved):
    """Saves so new that TMDB's API may not show them yet: {key: unix time}."""
    return {k: t for k, t in (saved or {}).items() if time.time() - t < API_LAG}


def next_check(rec):
    if rec["status"] == "partial":
        return st.after(hours=12) if rec.get("stuck") else st.iso(st.utcnow())
    if rec["status"] == "not_here":  # another run may get a runner that sees it; read_netflix_text.py makes it due at once
        return st.after(hours=min(3 * rec.get("tries", 1), 24))
    if rec["status"] == "waiting":
        return st.after(hours=12)
    if rec["status"] == "error":
        errors = rec.get("errors", 1)  # the first time it is usually a short network failure
        return st.after(hours=1 if errors < 2 else min(6 * errors, 168))
    if rec["status"] in ("unmatched", "no_episodes"):
        return st.after(days=21)
    if rec.get("failed"):
        return st.after(days=5)
    return st.after(days=3 if rec.get("airing") and rec.get("source") != "watcher" else 45)


class Worker:
    def __init__(self, k, data, minutes, dry=False, max_saves=0, languages=()):
        self.k, self.data, self.dry, self.max_saves, self.languages = k, data, dry, max_saves, set(languages)
        self.deadline = time.time() + minutes * 60
        self.pool = ThreadPoolExecutor(6)
        self.records, self.remote, self.saved_at = {}, st.Remote(), time.time()
        self.editor, self.samples, self.saves = None, [], Counter()
        self.fields = 0
        self.unread = Counter()  # source -> shows in a row that could not be read
        self.cfg = data.get("config") or {}
        self._nf = None
        self.started = time.time()
        self.first_429 = None

    def observe_rate_limit(self, retry_after):
        if self.first_429 is None:
            self.first_429 = {"at": st.iso(st.utcnow()), "saves_before": sum(self.saves.values()),
                              "retry_after_seconds": retry_after}
            log.warning("FIRST HTTP 429 worker %s: %s", self.k, json.dumps(self.first_429))
        elif self.first_429.get("retry_after_seconds") is None and retry_after is not None:
            self.first_429["retry_after_seconds"] = retry_after

    # -- state
    def save(self, force=False):
        if not force and time.time() - self.saved_at < SAVE_EVERY:
            return
        self.saved_at = time.time()
        if self.records:
            self.remote.put("w/%s.jsonl" % self.k, st.dump_lines(self.records.values()), "worker %s progress" % self.k)
        # A rate limit reported by another worker does not stop this one. The run logs (Dec 24-29) show that
        # when one worker got HTTP 429, the other workers, each on its own runner, kept saving for minutes
        # until they saw that report. Each worker stops only on its own 429 (Stop "rate_limited"), and the
        # report still makes the next run wait until TMDB's cooldown ends.

    def on_save(self, p, rec):
        if rec.get("status") == "filled":
            self.saves[self.editor.lang] += 1
            if isinstance(rec.get("filled"), list):
                self.fields += len(rec["filled"])
        if rec.get("status") != "failed" and self.current is not None:
            self.current.setdefault("recent", {})[p["key"]] = int(time.time())
        if rec.get("status") == "filled":
            if len(self.samples) < 40:
                self.samples.append({"key": p["key"], "fields": p["fields"]})
        if self.current is not None:
            self.current["filled"] = self.current_filled + self.editor.filled - self.editor_start
        self.save()

    # -- one show
    def read(self, item):
        """Returns (tv, pairs, raw texts, stats) or (None, status, details)."""
        extra = self.cfg.get("extra_locales") or []
        if item["source"] == "crunchyroll":
            import build_all_crunchyroll_plans as cr
            tv_id = item["rec"].get("tv") or item["info"].get("tv")
            if not tv_id:
                tv_id, info = cr.match_show(item["info"], load_json(cr.OVERRIDES, {}))
                if not tv_id:
                    return None, "unmatched", info.get("reason")
            eps, raw = ml.read_crunchyroll(self.pool, item["sid"], extra)
            tv, tm_eps = tmdb_regular_episodes(tmdb(), tv_id)
            if not tv:
                return None, "unmatched", "TMDB show %s does not exist any more" % tv_id
            pairs, stats = ml.map_crunchyroll(eps, tm_eps)
            return tv, pairs, raw, stats
        if item["source"] == "watcher":
            tv_id = item["info"]["tv"]
            if self.data.get("crunchyroll_tv", {}).get(str(tv_id), "done") != "done":
                return None, "waiting", "Crunchyroll goes first for this show"
            payload = self.remote.watcher_text(tv_id)
            if not payload or payload["tv"] != tv_id:
                raise RuntimeError("the prepared text could not be read")
            tv, tm_eps = tmdb_regular_episodes(tmdb(), tv_id)
            if not tv:
                return None, "unmatched", "TMDB show %s does not exist any more" % tv_id
            seasons = {}
            for e in tm_eps:
                seasons.setdefault(e["season_number"], []).append({"n": e["episode_number"], "name": e.get("name") or "", "date": e.get("air_date") or ""})
            pairs, moved = watcher.still_same(payload, seasons)
            return tv, pairs, payload["texts"], {"pairs": len(pairs), "renumbered_since": moved}
        import build_netflix_plans as nfp
        from sources.netflix import NetflixClient, NetflixSource
        if self._nf is None:
            self._nf = NetflixSource(locale=langs.EN, client=NetflixClient())
        nf, raw = self._nf.show(item["sid"]), None
        seen_ids = {str(s["video_id"]) for s in (nf or {}).get("seasons") or [] if s.get("episodes")}
        known_ids = {str(x) for x in item["info"].get("season_ids") or []}
        if not seen_ids or known_ids - seen_ids:
            # Netflix does not show everything everywhere. A part of a show is not the show: its season
            # numbers would shift. Use the text read ahead, or leave it for another runner.
            ahead = self.remote.netflix_text(item["sid"])
            if ahead:
                nf, raw = ahead
            elif not known_ids and not seen_ids:
                return None, "no_episodes", None
            elif not seen_ids or item["rec"].get("tries", 0) + 1 < PARTIAL_OK:
                return None, "not_here", "%d of %d seasons visible from this runner" % (len(known_ids & seen_ids), len(known_ids))
        found, tried = nfp.resolve_show(item["info"], nf, nfp.flatten(nf))
        if not found:
            return None, "unmatched", "; ".join("%s: %s" % (t["tmdb_tv"], t["why"]) for t in tried)[:300]
        if self.data.get("crunchyroll_tv", {}).get(str(found["tv_id"]), "done") != "done":
            return None, "waiting", "Crunchyroll goes first for this show"
        if raw is None:
            _, raw = ml.read_netflix(self.pool, self._nf, item["sid"], extra, nf)
        only = item["info"].get("only_seasons")
        if only and found["tv_id"] not in item["info"]["wikidata_tmdb_tv"]:
            return None, "unmatched", "not the TMDB show that was verified"
        pairs = [(x["netflix_id"], y["s"], y["n"]) for x, y in found["pairs"]
                 if not only or (y["s"] in only and (x["nf_season"], x["nf_episode"]) == (y["s"], y["n"]))]
        seen, unique = set(), []
        for p in pairs:
            if p[1:] not in seen:
                seen.add(p[1:])
                unique.append(p)
        return found["tv"], unique, raw, {"pairs": len(pairs)}

    def show(self, item):
        old = item.get("rec") or {}
        rec = {"id": item["id"], "source": item["source"], "status": "error", "checked_at": st.iso(st.utcnow()), "rules": RULES,
               "filled": old.get("filled", 0), "failed": dict(old.get("failed") or {}), "recent": recent_only(old.get("recent"))}
        for k in ("tv", "name", "languages", "popularity"):
            if old.get(k):
                rec[k] = old[k]
        if item["info"].get("digest"):
            rec["digest"] = item["info"]["digest"]  # another digest = there is new text
        if item["source"] == "movie":
            rec["rules"] = max(RULES, MOVIE_EDIT_FIX)
            return self._show_movie(item, old, rec)
        try:
            tv, pairs, raw, stats = (self.read(item) + (None,))[:4]
            if tv is None:
                rec.update(status=pairs, why=raw)
                if pairs == "not_here":
                    rec["tries"] = old.get("tries", 0) + 1
                log.info("%s: %s (%s)", item["id"], pairs, raw)
                return rec
            if item["source"] == "watcher":  # cleaned and checked when it was prepared
                texts, dropped, skip = raw, {}, set()
            else:
                (texts, dropped), skip = langs.genuine_texts(raw), set(self.cfg.get("skip_show_level") or ())
            missing, checked = ml.missing_items(tmdb, tv, pairs, texts, skip)
        except Stop:
            raise
        except Exception as e:  # noqa: BLE001
            log.exception("%s could not be read", item["id"])
            rec.update(errors=old.get("errors", 0) + 1, why=repr(e)[:300])
            return rec
        last = max([e for e in (tv.get("last_air_date"), (tv.get("next_episode_to_air") or {}).get("air_date")) if e] or [""])
        rec.update(tv=tv["id"], name=tv.get("name"), popularity=round(tv.get("popularity") or 0, 1), episodes=checked, match=stats,
                   airing=last >= st.after(days=-45)[:10], languages=sorted(langs.tmdb_code(x) for x in texts))
        if self.languages:
            missing = {k: v for k, v in missing.items() if k in self.languages}
        todo = {}
        for code, plans in missing.items():
            keep = [p for p in plans if p["key"] not in rec["recent"]
                    and (rec["failed"].get(p["key"], 0) < GIVE_UP or old.get("status") == "done")]
            if keep:
                todo[code] = keep
        left = sum(map(len, todo.values()))
        log.info("%s %s: %d episodes matched, %d languages with own text, %d saves needed", item["id"], tv.get("name"),
                 checked, len(texts), left)
        rec["left"] = left
        if self.dry:
            for code, plans in todo.items():
                log.info("  %s: %d  e.g. %s", code, len(plans), json.dumps(plans[-1]["fields"], ensure_ascii=False)[:220])
            log.info("  not provided: %s", json.dumps(dropped))
            rec["status"] = "partial" if left else "done"
            return rec
        self.write(tv["id"], todo, rec)
        return rec

    def _show_movie(self, item, old, rec):
        movie_id = item["info"]["movie"]
        try:
            payload = self.remote.watcher_movie_text(movie_id)
            if not payload or payload.get("movie") != movie_id:
                raise RuntimeError("the prepared movie text could not be read")
            mv_obj = tmdb().movie(movie_id)
            if not mv_obj:
                rec.update(status="unmatched", why="TMDB movie %s does not exist any more" % movie_id)
                return rec
            live_tr = tmdb().movie_translations(movie_id)
            texts = payload.get("texts") or {}
            missing = movies.movie_missing_items(mv_obj, live_tr, texts)
        except Stop:
            raise
        except Exception as e:  # noqa: BLE001
            log.exception("%s could not be read", item["id"])
            rec.update(errors=old.get("errors", 0) + 1, why=repr(e)[:300])
            return rec
        rec.update(
            movie=mv_obj["id"],
            name=mv_obj.get("title") or mv_obj.get("original_title"),
            popularity=round(mv_obj.get("popularity") or 0, 1),
            airing=False,
            languages=sorted(texts.keys()),
        )
        if self.languages:
            missing = {k: v for k, v in missing.items() if k in self.languages}
        todo = {}
        for code, plans in missing.items():
            keep = [p for p in plans if p["key"] not in rec["recent"]
                    and (rec["failed"].get(p["key"], 0) < GIVE_UP or old.get("status") == "done")]
            if keep:
                todo[code] = keep
        left = sum(map(len, todo.values()))
        log.info("%s %s: %d languages with own text, %d movie saves needed", item["id"], rec["name"], len(texts), left)
        rec["left"] = left
        if self.dry:
            for code, plans in todo.items():
                log.info("  %s: %s", code, json.dumps(plans[0]["fields"], ensure_ascii=False)[:220])
            rec["status"] = "partial" if left else "done"
            return rec
        self.write(mv_obj["id"], todo, rec)
        return rec

    def write(self, tv_id, todo, rec):
        ed = self.editor
        self.current, self.current_filled, self.editor_start = rec, rec["filled"], ed.filled
        rec.update(status="partial", next_check=st.iso(st.utcnow()))
        self.records[rec["id"]] = rec
        try:
            for code, plans in todo.items():
                ed.lang = code
                ed.run(tv_id, plans)
        finally:
            attempted = 0
            for p in (p for plans in todo.values() for p in plans):
                r = ed.synced["episodes"].pop(p["key"], None)
                if r is None:
                    continue  # not reached: stopped, or this language was skipped after three failures in a row
                attempted += 1
                if r.get("status") == "failed":
                    rec["failed"][p["key"]] = GIVE_UP if r.get("permanent") else rec["failed"].get(p["key"], 0) + 1
                else:
                    rec["failed"].pop(p["key"], None)
            again = sum(1 for plans in todo.values() for p in plans if 0 < rec["failed"].get(p["key"], 0) < GIVE_UP)
            rec["left"] = sum(map(len, todo.values())) - attempted + again
            rec["filled"] = self.current_filled + ed.filled - self.editor_start
            rec["checked_at"] = st.iso(st.utcnow())
            self.current = None
            # Only failures in this visit: do not come back at once, or one broken show eats every run.
            rec["stuck"] = bool(attempted) and ed.filled == self.editor_start and bool(again or rec["left"])
        if not rec["left"]:
            rec["status"] = "done"

    current = None

    def finish_record(self, rec):
        rec["next_check"] = next_check(rec)
        for k in ("failed", "recent", "stuck"):
            if not rec.get(k):
                rec.pop(k, None)
        self.records[rec["id"]] = rec

    def run(self):
        """Works through the list. Returns the reason it stopped."""
        for item in self.data["shows"]:
            if time.time() > self.deadline:
                return "deadline"
            if self.editor:
                self.editor.last_progress = time.time()  # reading a long show is not a hang
            src = item["source"]
            if self.unread[src] >= 3:  # the source does not answer here: its other shows wait for the next run
                continue
            self.filled_before = self.editor.filled if self.editor else 0
            rec = self.show_or_skip(item)
            self.finish_record(rec)
            self.save()
            self.unread[src] = self.unread[src] + 1 if rec["status"] == "error" else 0
        return "source_unavailable" if max(self.unread.values(), default=0) >= 3 else "finished"

    error_shows = 0  # shows in a row whose saves kept failing

    def show_or_skip(self, item):
        """Like show(), but a show whose saves keep failing (too_many_errors) is left for later instead of
        ending this worker while its other shows wait. Two such shows in a row still stop the worker."""
        try:
            rec = self.show(item)
        except Stop as e:
            rec = self.records.get(item["id"])
            if e.reason != "too_many_errors" or rec is None or self.editor is None:
                raise
            self.error_shows += 1
            rec["stuck"] = True
            self.editor.consecutive = 0
            log.error("%s: saves kept failing -> this show waits, the worker goes on to its next show", item["id"])
            if self.error_shows >= 2:
                self.finish_record(rec)
                self.save(force=True)
                raise
            return rec
        if self.editor is not None and self.editor.filled > self.filled_before:
            self.error_shows = 0
        return rec


def safe_work_minutes(minutes, started=None, now=None):
    # Keep the worker inside GitHub's six-hour job limit, leaving time to save its state.
    now = time.time() if now is None else now
    started = os.environ.get("WORKER_JOB_STARTED") if started is None else started
    if not started:
        return minutes  # local runs and tests
    elapsed = max(0, now - float(started)) / 60
    return max(0, min(minutes, 325, 335 - elapsed))


def cmd_work(a):
    with open(a.queue, encoding="utf-8") as f:
        data = json.load(f)
    a.minutes = safe_work_minutes(a.minutes)
    w = Worker(a.worker, data, a.minutes, dry=a.dry_run, max_saves=a.max_saves, languages=[x for x in a.languages.split(",") if x])
    if a.dry_run:
        return log.info("END %s", w.run())
    from playwright.sync_api import sync_playwright
    stop, retry_after = None, 0

    pace = data.get("pacing") if isinstance(data.get("pacing"), dict) else None
    if pace:  # the plan job chose the profile for this run
        a.min_delay = float(pace.get("min_delay", a.min_delay))
        a.max_delay = float(pace.get("max_delay", a.min_delay))
        a.post_submit_wait = float(pace.get("post_submit_wait", POST_SUBMIT_WAIT))
    else:
        a.max_delay = float(getattr(a, "max_delay", None) or a.min_delay)
    a.profile = (pace or {}).get("name")
    tmdb_web.POST_SUBMIT_WAIT = getattr(a, "post_submit_wait", POST_SUBMIT_WAIT)
    ended = None

    def metrics():
        end = ended or time.time()
        duration = max(0.001, end - w.started)
        saved = sum(w.saves.values())
        first = w.first_429
        # A stop requested by a challenge page is also a pause, even without an HTTP 429 response.
        limited = stop == "rate_limited"
        before = first["saves_before"] if first else (saved if limited else None)
        ra = first.get("retry_after_seconds") if first else None
        if ra is None and limited:
            value = max(w.editor.retry_after if w.editor else 0, sess.retry_after if "sess" in locals() else 0)
            ra = value or None
        return {
            "run_id": os.environ.get("GITHUB_RUN_ID", ""),
            "worker": str(a.worker),
            "started_at": st.iso(datetime.fromtimestamp(w.started, timezone.utc)),
            "ended_at": st.iso(datetime.fromtimestamp(end, timezone.utc)),
            "duration_minutes": round(duration / 60, 1),
            "saved": saved,
            "saves_per_hour": round(saved * 3600 / duration, 1),
            "saves_before_first_429": before,
            "first_429_at": first["at"] if first else (st.iso(datetime.fromtimestamp(end, timezone.utc)) if limited else None),
            "retry_after_seconds": ra,
            "stop": stop or "interrupted",
            "min_delay": a.min_delay,
            "max_delay": getattr(a, "max_delay", a.min_delay),
            "post_submit_wait": tmdb_web.POST_SUBMIT_WAIT,
            "profile": getattr(a, "profile", None),
            "fields": getattr(w, "fields", 0),
        }

    def write_metrics():
        try:
            m = metrics()
            log.info("WORKER STRETCH %s", json.dumps(m, sort_keys=True))
            w.remote.put("metrics/%s.json" % a.worker, json.dumps(m), "worker %s statistics [skip ci]" % a.worker)
        except Exception as e:  # statistics must not prevent saving the cooldown or finishing
            log.warning("worker statistics were not saved: %s", repr(e)[:200])

    def hung():
        w.save(force=True)
        write_metrics()

    tmdb_web.rate_limit_observer = w.observe_rate_limit
    with sync_playwright() as pw:
        sess = BrowserSession(pw)
        try:
            try:
                sess.recycle("first login")  # three tries
            except Stop as e:
                stop = e.reason
                log.error("TMDB login failed: %s %s", stop, repr(e.__cause__)[:300])
            if not stop:
                w.editor = LanguageEditor(None, {"episodes": {}}, min_delay=a.min_delay, max_delay=getattr(a, "max_delay", a.min_delay), deadline=w.deadline,
                                          on_save=w.on_save, max_episodes=a.max_saves, session=sess, api=None,
                                          state_writer=lambda s: None)
                start_watchdog(lambda: w.editor, hung, limit_s=1500)
                try:
                    stop = w.run()
                except Stop as e:
                    stop = e.reason
                    retry_after = w.editor.retry_after
            retry_after = max(retry_after, sess.retry_after)
        finally:
            ended = time.time()
            tmdb_web.rate_limit_observer = None
            for r in w.records.values():
                r.setdefault("next_check", st.iso(st.utcnow()))
            w.save(force=True)
            sess.close()
    if stop == "rate_limited":
        until = st.after(seconds=max(retry_after, 1800) + 60)
        log.warning("TMDB asked us to slow down -> the whole feeder waits until %s", until)
        w.remote.put("cool/%s.json" % a.worker, json.dumps({"until": until, "reason": "TMDB rate limit"}), "pause")
    elif stop == "login_lost":
        w.remote.put("login/%s.json" % a.worker, json.dumps({"at": st.iso(st.utcnow())}), "login failed")
    write_metrics()
    log.info("END %s: %s", stop, dict(w.saves))
    for s in w.samples[:15]:
        log.info("SAMPLE %s", json.dumps(s, ensure_ascii=False)[:400])


# ------------------------------------------------------------------ finish
RIYADH = timezone(timedelta(hours=3))
KNOWN_DAILY = {"2026-12-24": 90797}   # earlier runs of that day already dropped out of the last-48 list


def riyadh_day(at):
    t = datetime.fromisoformat(at)
    if t.tzinfo is None:
        t = t.replace(tzinfo=timezone.utc)
    return t.astimezone(RIYADH).date().isoformat()


def update_daily(control):
    """Add every finished run to control["daily"] (saved fields per Riyadh day). Safe to run twice."""
    daily = dict(control.get("daily") or {})
    counted = set(control.get("daily_counted") or [])
    runs = control.get("runs") or []
    fresh = not control.get("daily_counted") and not control.get("daily")
    for run in runs:
        at = run.get("at")
        if not at or at in counted:
            continue
        day = riyadh_day(at)
        daily[day] = daily.get(day, 0) + int(run.get("saved") or 0)
        counted.add(at)
    if fresh:
        for day, total in KNOWN_DAILY.items():
            daily[day] = max(daily.get(day, 0), total)
    keep = {r.get("at") for r in runs}
    control["daily"] = dict(sorted(daily.items()))
    control["daily_counted"] = sorted(a for a in counted if a in keep)
def seconds_between(start, end):
    return max(0.0, (datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds())


def record_stretch(control, metrics, waiting):
    """Combine consecutive runs between TMDB cooldowns. Separate from the daily totals."""
    metrics = [m for m in metrics if isinstance(m, dict) and m.get("started_at") and m.get("ended_at")]
    if not metrics:
        return None
    history = list(control.get("stretches") or [])
    pacing = {"min_delay": metrics[0].get("min_delay"), "post_submit_wait": metrics[0].get("post_submit_wait")}
    if metrics[0].get("max_delay") is not None:
        pacing["max_delay"] = metrics[0].get("max_delay")
    profile_name = metrics[0].get("profile")
    def same_pacing(old):
        old = old or {}
        # stretches recorded before max_delay existed have no max_delay: then it equals min_delay
        norm = lambda x: (x.get("min_delay"), x.get("post_submit_wait"),
                          x.get("max_delay") if x.get("max_delay") is not None else x.get("min_delay"))
        return norm(old) == norm(pacing)
    if history and not history[-1].get("closed") and same_pacing(history[-1].get("pacing")) \
            and (not profile_name or history[-1].get("profile") in (None, profile_name)):
        stretch = history[-1]
    else:
        if history and not history[-1].get("closed"):
            history[-1]["closed"] = True
        stretch = {"started_at": min(m["started_at"] for m in metrics), "runs": [], "saved": 0,
                   "active_minutes": 0, "pacing": pacing, "workers": {}, "closed": False,
                   "retry_after_seconds": None, "first_429_at": None}
        if profile_name:
            stretch["profile"] = profile_name
        history.append(stretch)

    start = min(m["started_at"] for m in metrics)
    end = max(m["ended_at"] for m in metrics)
    stretch["ended_at"] = max(stretch.get("ended_at") or end, end)
    stretch["runs"] = (stretch["runs"] + [metrics[0].get("run_id") or end])[-24:]
    stretch["active_minutes"] = round(stretch["active_minutes"] + seconds_between(start, end) / 60, 1)
    for m in metrics:
        k = str(m["worker"])
        v = stretch["workers"].setdefault(k, {"saved": 0, "saves_before_first_429": None,
                                              "retry_after_seconds": None, "stop": None})
        before = m.get("saves_before_first_429")
        if v["saves_before_first_429"] is None and before is not None:
            v["saves_before_first_429"] = v["saved"] + before
            v["retry_after_seconds"] = m.get("retry_after_seconds")
        v["saved"] += int(m.get("saved") or 0)
        v["stop"] = m.get("stop")
        stretch["saved"] += int(m.get("saved") or 0)
        if isinstance(m.get("fields"), (int, float)):
            stretch["fields"] = int(stretch.get("fields") or 0) + int(m["fields"])
        at = m.get("first_429_at")
        if at and (stretch["first_429_at"] is None or at < stretch["first_429_at"]):
            stretch["first_429_at"] = at
            stretch["retry_after_seconds"] = m.get("retry_after_seconds")
    duration = seconds_between(stretch["started_at"], stretch["ended_at"])
    stretch["duration_minutes"] = round(duration / 60, 1)
    stretch["saves_per_hour"] = round(stretch["saved"] * 3600 / duration, 1) if duration else 0
    stretch["retry_after_seconds_all"] = sorted({v["retry_after_seconds"] for v in stretch["workers"].values()
                                                  if v.get("retry_after_seconds") is not None})
    stretch["closed"] = bool(waiting or any(m.get("first_429_at") for m in metrics))
    if profile_name and not stretch.get("profile"):
        stretch["profile"] = profile_name
    stretch["worker_count"] = len(stretch["workers"])
    control["stretches"] = history[-12:]
    return stretch


def summary(shows, control):
    states = Counter(r["status"] for r in shows.values())
    by_lang = Counter(x for r in shows.values() for x in r.get("languages") or [])
    recent = sorted((r for r in shows.values() if r.get("filled")), key=lambda r: r["checked_at"], reverse=True)[:60]
    return {"updated_at": st.iso(st.utcnow()), "shows_total": (control.get("totals") or {}).get("shows", len(shows)),
            "shows_checked": len(shows), "states": dict(states), "saves": sum(r.get("filled", 0) for r in shows.values()),
            "failed": sum(len(r.get("failed") or {}) for r in shows.values()),
            "waiting_until": control.get("cooldown_until") if (control.get("cooldown_until") or "") > st.iso(st.utcnow()) else None,
            "daily": dict(sorted((control.get("daily") or {}).items())),
            "languages": dict(by_lang.most_common()),
            "recent": [{k: r.get(k) for k in ("name", "tv", "source", "filled", "left", "status", "checked_at")} for r in recent]}


def cmd_finish(a):
    before = {r["id"]: r.get("filled", 0) for r in st.read_lines(os.path.join(a.state, "shows.jsonl"))}
    touched = sum(len(st.read_lines(f)) for f in glob.glob(os.path.join(a.state, "w", "*.jsonl")))
    shows, control = st.merge(a.state)
    if not touched and glob.glob(os.path.join(a.state, "login", "*.json")):
        control.update(cooldown_until=max(control.get("cooldown_until") or "", st.after(hours=2)),
                       cooldown_reason="TMDB login did not work")
    saved = sum(r.get("filled", 0) - before.get(k, 0) for k, r in shows.items())
    now = st.iso(st.utcnow())
    good = [r for r in shows.values() if r["checked_at"] and r["status"] != "error"]
    progress = touched > 0 and (saved > 0 or any(r["checked_at"] > (control.get("last_finish") or "") for r in good))
    control["last_finish"] = now
    for r in shows.values():
        if "recent" in r:
            r["recent"] = recent_only(r["recent"])
            if not r["recent"]:
                r.pop("recent")
    control["runs"] = ((control.get("runs") or []) + [{"at": now, "saved": saved, "shows": touched}])[-48:]
    update_daily(control)
    metric_files = sorted(glob.glob(os.path.join(a.state, "metrics", "*.json")))
    stretch = None
    try:
        waiting_now = (control.get("cooldown_until") or "") > now
        stats = {"stretches": json.loads(json.dumps(control.get("stretches") or []))}
        stretch = record_stretch(stats, [st.read_json(f, {}) for f in metric_files], waiting_now)
        if stretch is not None:
            control["stretches"] = stats["stretches"]
    except Exception as e:  # keep the normal state and daily totals even if statistics fail
        log.warning("stretch statistics were not recorded: %s", repr(e)[:200])
    st.save_merged(a.state, shows, control)
    for f in metric_files:
        os.remove(f)
    if stretch is not None:
        log.info("STRETCH %s", json.dumps(stretch, ensure_ascii=False, sort_keys=True))
    out = summary(shows, control)
    st.write_json(os.path.join(ROOT, "docs", "languages.json"), out)
    waiting = bool(out["waiting_until"])
    log.info("run saved %d, touched %d shows; state: %s", saved, touched, out["states"])
    # Continue at once after real progress; otherwise the schedule tries again later.
    # After a TMDB cooldown the next run is started now too: its plan waits until the cooldown ends.
    write_outputs(again="true" if (progress and not waiting) or waiting else "false", saved=saved)


def cmd_look(a):
    src, sid = a.only.split(":")
    info = {"show_id": sid, "id": sid}
    if src == "watcher":
        info = {"tv": int(sid)}
    elif src == "movie":
        info = {"movie": int(sid)}
    elif src == "netflix":
        info = load_json(os.path.join(ROOT, "state", "netflix_catalog.json"), {})["shows"][sid]
    else:
        info = next((s for s in load_json(os.path.join(ROOT, "data", "cr_series_catalog.json"), {})["series"] if s["id"] == sid), info)
    w = Worker(0, {"shows": [{"id": a.only, "source": src, "sid": sid, "info": info, "rec": {}}], "config": load_json(CONFIG, {})}, 60, dry=True)
    w.run()
    log.info(json.dumps(w.records, ensure_ascii=False))


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("plan")
    p.add_argument("--state", required=True)
    p.add_argument("--workers", type=int, default=16)
    p.add_argument("--out", default="queue")
    p.add_argument("--only", default="", help="source:id,... (sample runs)")
    p = sub.add_parser("work")
    p.add_argument("--queue", required=True)
    p.add_argument("--worker", default="0")
    p.add_argument("--minutes", type=float, default=55)
    p.add_argument("--min-delay", type=float, default=3)
    p.add_argument("--max-delay", type=float, default=None, help="upper end of a random delay (default: min-delay)")
    p.add_argument("--post-submit-wait", type=float, default=POST_SUBMIT_WAIT)
    p.add_argument("--max-saves", type=int, default=0)
    p.add_argument("--languages", default="", help="TMDB codes, empty = all")
    p.add_argument("--dry-run", action="store_true")
    p = sub.add_parser("finish")
    p.add_argument("--state", required=True)
    p = sub.add_parser("look")
    p.add_argument("--only", required=True)
    a = ap.parse_args()
    setup_logging()
    {"plan": cmd_plan, "work": cmd_work, "finish": cmd_finish, "look": cmd_look}[a.cmd](a)


if __name__ == "__main__":
    main()
