#!/usr/bin/env python3
"""Prepare the text of Watcher-Data (Shahid, StarzPlay, TOD, Prime Video, Netflix) for the all-language feeder.

  python build_watcher_text.py --folder watcher-text --state state-ml [--minutes 30] [--publish] [--if-changed]

  1. download the feeds named in feeds.json and check both SHA-256 digests;
  2. clean the text and find each series on TMDB (core/watcher.py has the rules);
  3. keep seasons numbered exactly like TMDB, and from the others the episodes that are proven to be one TMDB episode
     (Episode Groups, titles, synopses, dates, lengths); the rest goes to pending_mismatches.json, never to TMDB;
  4. write the branch watcher-text:
       index.json                what the plan needs: TMDB show -> name, fields missing, digest
       wt/<tmdb id>.json.gz      verified episodes and their text for one worker visit
       matches.json.gz           decisions, so only new or changed series are looked up next time
       pending_mismatches.json   seasons (and parts of seasons) with another numbering, for later
       new_netflix.json          verified Netflix series the feeder's own Netflix reader did not know
Only series are used: the feeder writes TV shows and episodes. TMDB is only read here, slowly.
"""
import argparse
import gzip
import hashlib
import json
import logging
import os
import re
import sqlite3
import subprocess
import tempfile
import threading
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

import requests

from _common import ROOT, setup_logging, tmdb_client
from core import langs, mlstate as st, shahid_index as si, watcher as wr
from core.state import load_json

log = logging.getLogger("sync")
SOURCE = "https://raw.githubusercontent.com/redwolf966/Watcher-Data/HEAD/"
RELEASE = "https://github.com/redwolf966/Watcher-Data/releases/download/%s/%s"
RULES = 3             # raise it when the matching rules change: every series is then checked again
OVERRIDES = os.path.join(ROOT, "data", "watcher_overrides.json")  # verified platform work -> TMDB show
AGAIN_DAYS = {"matched": 30, "unmatched": 21}
RATE = 12.0           # TMDB API reads per second, all threads together
READER_HAS = ("done", "partial", "waiting")  # the feeder's own Netflix reader takes care of these


# ------------------------------------------------------------------ download
def fetch(url, sha, content_sha, path):
    if os.path.exists(path) and hashlib.sha256(open(path, "rb").read()).hexdigest() == content_sha:
        return path
    r = requests.get(url, timeout=300)
    r.raise_for_status()
    if hashlib.sha256(r.content).hexdigest() != sha:
        raise RuntimeError("wrong sha256: " + url)
    data = gzip.decompress(r.content)
    if hashlib.sha256(data).hexdigest() != content_sha:
        raise RuntimeError("wrong contentSha256: " + url)
    with open(path, "wb") as f:
        f.write(data)
    return path


def download(work_dir):
    os.makedirs(work_dir, exist_ok=True)
    feeds = requests.get(SOURCE + "feeds.json", timeout=60).json()
    manifest = requests.get(SOURCE + "manifest.json", timeout=60).json()
    out = {}
    for p in wr.PLATFORMS:
        x = feeds["platforms"][p]["feeds"]["texts"]
        y = manifest["platforms"][p]["files"]["full"]
        out[p] = (fetch(x["url"], x["sha256"], x["contentSha256"], os.path.join(work_dir, p + "-texts.jsonl")),
                  fetch(RELEASE % (y["version"], y["name"]), y["sha256"], y["contentSha256"], os.path.join(work_dir, p + "-full.jsonl")))
    return feeds["version"], out


# ------------------------------------------------------------------ one platform work
def iso_day(v):
    v = str(v or "")
    if re.match(r"\d{4}-\d\d-\d\d", v):
        return v[:10]
    for f in ("%B %d, %Y", "%b %d, %Y"):
        try:
            return datetime.strptime(v, f).date().isoformat()
        except ValueError:
            pass
    return ""


def people(rows):
    out = []
    for r in rows or []:
        out += [r] if isinstance(r, str) else [n for n in (r.get("names") or {}).values() if n]
    return out


def number(v):
    return int(v) if re.fullmatch(r"\d+", str(v if v is not None else "").strip()) else None


def load_works(platform, texts_path, full_path):
    """Series of one platform: text from the texts feed; cast, years and dates from the full records."""
    text = defaultdict(dict)
    with open(texts_path, encoding="utf-8") as f:
        for ln in f:
            r = json.loads(ln)
            key = {"work": "w", "season": "s:%s" % r["seasonId"], "episode": "e:%s" % r["episodeId"]}[r["level"]]
            text[r["workId"]][key] = (r.get("titles") or {}, r.get("descriptions") or {})
    with open(full_path, encoding="utf-8") as f:
        for ln in f:
            r = json.loads(ln)
            if r.get("type") not in ("SERIES", "SHOW"):
                continue
            mine = text.get(str(r["id"]), {})
            titles, descriptions = mine.get("w", ({}, {}))
            seasons, years = [], {number(r.get("year"))}
            for s in r.get("seasons") or []:
                n, eps, sy = number(s.get("number")), [], set()
                for e in s.get("episodes") or []:
                    et, ed = mine.get("e:%s" % e["id"], ({}, {}))
                    day = iso_day(e.get("releaseDateISO") or e.get("releaseDate"))
                    made = number(str(e.get("productionYear") or iso_day(e.get("productionDate"))[:4] or day[:4]))
                    sy.add(made)
                    eps.append({"id": str(e["id"]), "n": number(e.get("n")), "titles": et, "descriptions": ed, "date": day,
                                "secs": e["duration"] if isinstance(e.get("duration"), (int, float)) else 0})
                if not n or not eps:
                    continue
                sy.discard(None)
                if number(s.get("releaseYear")):
                    sy.add(number(s["releaseYear"]))
                years |= sy
                seasons.append({"id": str(s["id"]), "number": n, "episodes": eps, "year": min(sy) if sy else None,
                                "descriptions": mine.get("s:%s" % s["id"], ({}, {}))[1]})
            if platform == "amazon":
                # a Prime Video work is one season; its description is that season's
                titles = {k: v for k, v in (r.get("parentTitle") or titles).items() if v}
                if [s["number"] for s in seasons] != [1]:
                    descriptions = {}
            local = r.get("localizedCredits") or {}
            dialect = r.get("dialect") or ""
            arabic = None
            if "مدبلج" in dialect:
                arabic = False
            elif dialect.strip() and not re.search("لا ينطبق|متعدد|الإنجليزية|الفرنسية|الأجنبية", dialect):
                arabic = True
            years.discard(None)
            seasons.sort(key=lambda x: x["number"])
            yield {"platform": platform, "id": str(r["id"]), "titles": titles, "descriptions": descriptions, "seasons": seasons,
                   "years": years, "arabic": arabic,
                   "cast": people(r.get("cast")) + [n for v in local.values() for n in v.get("cast") or []],
                   "directors": people(r.get("directors")) + people(r.get("creators"))}


def fingerprint(work, override=None):
    """Changes when something changes that matching depends on (not when only new text arrives)."""
    basis = [RULES, work["titles"], sorted(work["years"]), [(s["number"], [(e["id"], e["n"], e["titles"].get("en")) for e in s["episodes"]]) for s in work["seasons"]]]
    if override:
        basis.append(["override", override])
    return hashlib.sha256(json.dumps(basis, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]


# ------------------------------------------------------------------ TMDB
class Reader:
    """Paced TMDB reads for several threads; answers are kept in a local file when --cache is given."""

    def __init__(self, cache=None):
        self.local, self.lock, self.next, self.calls = threading.local(), threading.Lock(), 0.0, 0
        self.db = sqlite3.connect(cache, check_same_thread=False) if cache else None
        if self.db:
            self.db.execute("create table if not exists c (k text primary key, v text)")

    def get(self, path, trim, tag="", **params):
        key = tag + path + json.dumps(params, sort_keys=True, ensure_ascii=False)
        if self.db:
            with self.lock:
                row = self.db.execute("select v from c where k=?", (key,)).fetchone()
            if row:
                return json.loads(row[0])
        with self.lock:
            at = max(time.time(), self.next)
            self.next = at + 1 / RATE
            self.calls += 1
        time.sleep(max(0, at - time.time()))
        if not hasattr(self.local, "t"):
            self.local.t = tmdb_client()
            self.local.t.pause = 0
        data = trim(self.local.t.get(path, use_cache=False, **params))
        if self.db:
            with self.lock:
                self.db.execute("insert or replace into c values (?,?)", (key, json.dumps(data, ensure_ascii=False)))
                self.db.commit()
        return data

    def search(self, query, lang="en-US"):
        return self.get("/search/tv", lambda d: [
            {"id": x["id"], "names": [x.get("name"), x.get("original_name")], "first": x.get("first_air_date") or ""}
            for x in (d or {}).get("results") or []], query=query, language=lang, include_adult="false")

    def structure(self, tv):
        blocks = ["aggregate_credits", "alternative_titles", "translations", "episode_groups"]
        d = self.get("/tv/%s" % tv, trim_show, language="en-US", append_to_response=",".join(blocks + ["season/%d" % i for i in range(1, 17)]))
        if d and d["last_season"] > 16:
            for a in range(17, min(d["last_season"], 96) + 1, 20):
                more = self.get("/tv/%s" % tv, trim_seasons, language="en-US", append_to_response=",".join("season/%d" % i for i in range(a, a + 20)))
                d["seasons"].update(more)
        if d:
            d["seasons"] = {int(k): v for k, v in d["seasons"].items()}
        return d

    def details(self, tv, seasons):
        """{season: episodes with name, date, runtime and synopsis in English and Arabic}: what other numbering is checked with."""
        out, seasons = {}, sorted(s for s in seasons if s > 0)
        for lang, end in (("en-US", ""), ("ar-SA", "_ar")):
            for a in range(0, len(seasons), 20):
                got = self.get("/tv/%s" % tv, trim_details, tag="details:", language=lang, append_to_response=",".join("season/%d" % s for s in seasons[a:a + 20]))
                for s, eps in got.items():
                    here = out.setdefault(int(s), {})
                    for n, name, date, runtime, text in eps:
                        e = here.setdefault(n, {"n": n, "name": "", "date": date, "runtime": runtime, "overview": ""})
                        e.update({"name" + end: name, "overview" + end: text})
        return {s: list(eps.values()) for s, eps in out.items()}

    def group(self, gid):
        return self.get("/tv/episode_group/%s" % gid, trim_group, tag="group:")

    def filled(self, tv, lang, seasons):
        """{(season, episode): (has title, has overview)} in one language. A show without any reads as empty."""
        out = {}
        seasons = sorted(seasons)
        for a in range(0, len(seasons), 20):
            got = self.get("/tv/%s" % tv, trim_filled, language=lang, append_to_response=",".join("season/%d" % s for s in seasons[a:a + 20]))
            out.update({tuple(map(int, k.split(":"))): v for k, v in got.items()})
        return out


def trim_seasons(d):
    out = {}
    for k, v in (d or {}).items():
        if k.startswith("season/") and v:
            out[k[7:]] = [{"n": e["episode_number"], "name": e.get("name") or "", "date": e.get("air_date") or ""} for e in v.get("episodes") or []]
    return out


def trim_details(d):
    return {k[7:]: [[e["episode_number"], e.get("name") or "", e.get("air_date") or "", e.get("runtime") or 0, e.get("overview") or ""] for e in v.get("episodes") or []]
            for k, v in (d or {}).items() if k.startswith("season/") and v}


def trim_group(d):
    """An Episode Group; its episodes keep TMDB's own season and episode number."""
    def order(rows):
        return sorted(rows or [], key=lambda x: x.get("order") or 0)

    return d and {"id": d["id"], "name": d.get("name") or "", "type": d.get("type"), "groups": [
        {"name": g.get("name") or "", "episodes": [[e.get("season_number") or 0, e.get("episode_number")] for e in order(g.get("episodes"))]} for g in order(d.get("groups"))]}


def trim_filled(d):
    return {"%s:%s" % (k[7:], e["episode_number"]): [bool(e.get("name")) and not langs.is_generic(e["name"]), bool(e.get("overview"))]
            for k, v in (d or {}).items() if k.startswith("season/") and v for e in v.get("episodes") or []}


def trim_show(d):
    if not d:
        return None
    credits = d.get("aggregate_credits") or {}
    trans = {}
    for t in (d.get("translations") or {}).get("translations") or []:
        x = t.get("data") or {}
        trans["%s-%s" % (t["iso_639_1"], t["iso_3166_1"])] = [(x.get("name") or "").strip(), (x.get("overview") or "").strip()]
    names = [d.get("name"), d.get("original_name")] + [x.get("title") for x in (d.get("alternative_titles") or {}).get("results") or []] + [v[0] for v in trans.values()]
    cast = sorted(credits.get("cast") or [], key=lambda c: c.get("order", 999))[:60]
    crew = [c for c in credits.get("crew") or [] if any(re.search("Director|Creator|Producer", j.get("job") or "") for j in c.get("jobs") or [])][:80]
    return {"id": d["id"], "name": d.get("name"), "names": sorted({n for n in names if n}), "first": d.get("first_air_date") or "",
            "language": d.get("original_language"), "popularity": d.get("popularity") or 0,
            "cast": sorted({n for c in cast for n in (c.get("name"), c.get("original_name")) if n}),
            "crew": sorted({n for c in crew + (d.get("created_by") or []) for n in (c.get("name"), c.get("original_name")) if n}),
            "overview": {"en": d.get("overview") or "", "ar": next((v[1] for k, v in trans.items() if k.startswith("ar-") and v[1]), "")},
            "translations": {k: [bool(v[0]), bool(v[1])] for k, v in trans.items()},
            "groups": [{"id": g["id"], "name": g.get("name"), "type": g.get("type"), "episodes": g.get("episode_count"), "groups": g.get("group_count")}
                       for g in (d.get("episode_groups") or {}).get("results") or []],
            "last_season": max([s.get("season_number") or 0 for s in d.get("seasons") or []] or [0]), "seasons": trim_seasons(d)}


def queries(work):
    out = []
    for k in ("en", "ar", "und", "fr"):
        t = langs.clean(work["titles"].get(k) or "").replace("\n", " ")
        for q in (t, re.sub(r"\s*(?:[-–|(\[]\s*(?:4k|uhd|dubbed|subbed|مدبلج|مترجم|ar(?:abic)?\s*dub(?:bed)?).*|\((?:19|20)\d\d\))\s*$", "", t, flags=re.I)):
            if q and q not in out:
                out.append(q)
    return out[:5]


def find(tm, work, hints=()):
    """The TMDB show, or (None, reason). Two shows that fit equally well are left alone."""
    first_year = min(work["years"]) if work["years"] else None
    tried, good = {}, []
    for tv in hints:
        d = tm.structure(tv)
        if d:
            tried[tv] = wr.identity(work, d)
            if tried[tv][0]:
                good.append((tried[tv][1], d))
    for q in queries(work):
        if good and max(g[0] for g in good) >= 5:
            break
        rows = [x for x in tm.search(q) if not x["first"] or not work["years"] or int(x["first"][:4]) <= max(work["years"]) + 1]
        rank = sorted(range(len(rows)), key=lambda i: (
            -max(wr.ratio(a, b) for a in queries(work) for b in rows[i]["names"] if b) if any(rows[i]["names"]) else 0,
            abs(int((rows[i]["first"] or "0")[:4] or 0) - (first_year or 0)), i))
        for x in [rows[i] for i in rank[:4]]:
            if x["id"] in tried:
                continue
            d = tm.structure(x["id"])
            tried[x["id"]] = wr.identity(work, d) if d else (False, 0, "gone")
            if tried[x["id"]][0]:
                good.append((tried[x["id"]][1], d))
    if not good:
        best = max(tried.items(), key=lambda kv: kv[1][1], default=None)
        return None, ("%s: %s" % (best[0], best[1][2]) if best else "no TMDB show with this name")
    good.sort(key=lambda g: -g[0])
    if len(good) > 1 and good[0][0] == good[1][0]:
        return None, "ambiguous: TMDB %s and %s fit equally" % (good[0][1]["id"], good[1][1]["id"])
    return good[0][1], tried[good[0][1]["id"]][2]


def decide(tm, work, hints=(), override=None):
    if override:
        # a verified link (data/watcher_overrides.json): the show is known, only its episodes are checked
        show, why = tm.structure(override), "verified override"
        if not show:
            return {"fp": fingerprint(work, override), "at": st.iso(st.utcnow()), "status": "unmatched", "why": "override: TMDB %s not found" % override}
    else:
        show, why = find(tm, work, hints)
    rec = {"fp": fingerprint(work, override), "at": st.iso(st.utcnow()), "status": "matched" if show else "unmatched", "why": why[:300]}
    if override and show:
        rec["override"] = True
    if not show:
        return rec
    ready, held = wr.check_seasons(work, show)
    rec.update(tv=show["id"], name=show["name"], popularity=round(show["popularity"], 1), held=held,
               ready={str(s): len(show["seasons"][s]) for s in ready}, ids={str(s): [[i, n] for i, n in rows] for s, rows in ready.items()},
               language=show["language"], show_level=show["translations"])
    if held:
        rec["groups"] = [g for g in show["groups"] if g["groups"] and g["episodes"]][:12]
        rec["tmdb_seasons"] = {str(s): len(v) for s, v in show["seasons"].items()}
        details = tm.details(show["id"], show["seasons"])
        mapped = wr.map_other_numbering(work, details, [g for g in (tm.group(x["id"]) for x in rec["groups"]) if g], held)
        # a season with TMDB's numbering keeps its episodes
        own = {(int(s), n) for s, rows in rec["ids"].items() for _, n in rows}
        for m in mapped.values():
            m["rows"] = [list(r) for r in m["rows"] if tuple(r[1:]) not in own]
        rec["mapped"] = {str(s): m for s, m in mapped.items() if m["rows"]}
        there = {"%s:%s" % (s, e["n"]): [e["date"], e["name"]] for s, eps in details.items() for e in eps}
        used = {"%s:%s" % tuple(r[1:]) for m in rec["mapped"].values() for r in m["rows"]}
        rec["targets"] = {k: there[k] for k in sorted(used)}
        rec["sizes"] = {str(s): len(details[s]) for s in {int(k.split(":")[0]) for k in used}}
    return rec


# ------------------------------------------------------------------ what is still empty on TMDB
def missing_count(tm, payload, rec):
    """{language: [titles, overviews]} that are empty on TMDB (an estimate for the plan; the edit form decides)."""
    out = {}
    for loc, items in payload["texts"].items():
        code = langs.tmdb_code(loc)
        seasons = {int(k.split(":")[0]) for k in items if k != wr.SHOW}
        have = tm.filled(payload["tv"], code, seasons) if seasons else {}
        n = [0, 0]
        for k, (t, o) in items.items():
            if k == wr.SHOW:
                a, b = (rec["show_level"].get(code) or [False, False])
                a = a or langs.base(code) == rec["language"]
            else:
                a, b = have.get(tuple(map(int, k.split(":"))), (False, False))
            n[0] += bool(t) and not a
            n[1] += bool(o) and not b
        if any(n):
            out[code] = n
    return out


def keep_texts(before, after):
    """after, with every text of before kept: a second source may only add text, never remove it."""
    out = {loc: dict(items) for loc, items in after.items()}
    for loc, items in before.items():
        mine = out.setdefault(loc, {})
        for k, (t, o) in items.items():
            a, b = mine.get(k, ("", ""))
            mine[k] = (a or t, b or o)
    return out


# ------------------------------------------------------------------ all together
def read_gz(path, default):
    try:
        with gzip.open(path, "rt", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def write_gz(path, data):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "wb") as f:
        f.write(gzip.compress(json.dumps(data, ensure_ascii=False, sort_keys=True).encode(), mtime=0))


def build(a):
    if isinstance(getattr(a, "local", ""), str) and a.local:
        version = requests.get(SOURCE + "feeds.json", timeout=60).json()["version"]
        files = {p: (os.path.join(getattr(a, "local", ""), p + "-texts.jsonl"), os.path.join(getattr(a, "local", ""), p + "-full.jsonl")) for p in wr.PLATFORMS}
    else:
        version, files = download(a.work)
    index_path = "" if getattr(a, "no_shahid_index", False) is True else ((a.shahid_index if isinstance(getattr(a, "shahid_index", ""), str) else "") or si.download(a.work))
    index = si.read(index_path) if index_path else None
    overrides = {k: v["tv"] for k, v in (load_json(OVERRIDES, {}).get("shows") or {}).items()}
    stamp = "%s+%s" % (si.digest(index_path), hashlib.sha256(json.dumps(overrides, sort_keys=True).encode()).hexdigest()[:8])
    old = st.read_json(os.path.join(a.folder, "index.json"), {})
    known = read_gz(os.path.join(a.folder, "matches.json.gz"), {})
    if a.if_changed and old.get("version") == version and old.get("rules") == RULES and old.get("sources", stamp) == stamp and not old.get("unfinished"):
        log.info("Watcher-Data %s is already prepared", version)
        return None
    end, tm = time.time() + a.minutes * 60, Reader(a.cache)
    catalog = load_json(os.path.join(ROOT, "state", "netflix_catalog.json"), {}).get("shows") or {}
    records, _ = st.merge(a.state) if a.state else ({}, {})
    works, stats = [], {p: Counter() for p in wr.PLATFORMS}
    index_stats, shahid_untexted = Counter(), []
    for p in wr.PLATFORMS:
        if a.platforms and p not in a.platforms:
            continue
        for w in load_works(p, *files[p]):
            stats[p]["series"] += 1
            w["texts"] = wr.clean_work(w)
            if p == "netflix" and w["id"] not in catalog and w["seasons"]:
                stats[p]["not_in_netflix_catalog"] += 1
            elif not w["texts"]:
                if p == "shahid":
                    shahid_untexted.append(w)  # the Shahid artwork index may have text for it
                continue
            if w["texts"]:
                stats[p]["with_text"] += 1
                stats[p]["with_arabic"] += "ar-SA" in w["texts"]
                stats[p]["with_episode_text"] += any(k != wr.SHOW for items in w["texts"].values() for k in items)
            works.append(w)
        log.info("%s: %s", p, dict(stats[p]))
    # Arabic episode text first, so a short run still prepares what matters most
    works.sort(key=lambda w: -len(w["texts"].get("ar-SA") or {}))
    works = works[:a.limit] if a.limit else works
    late = []
    # The Shahid artwork index fills text only. Shows are matched on Watcher-Data alone, so a match never changes
    # because of the index; its text is added after the decisions (below).
    shahid_works = [w for w in works if w["platform"] == "shahid"] + shahid_untexted
    for w in works:
        w["fp"] = fingerprint(w, overrides.get("%s:%s" % (w["platform"], w["id"])))

    def one(w):
        key = "%s:%s" % (w["platform"], w["id"])
        rec = known.get(key)
        override = overrides.get(key)
        if rec and rec["fp"] == w["fp"] and rec["at"] > st.after(days=-AGAIN_DAYS[rec["status"]]):
            return
        if time.time() > end:
            late.append(key)
            return
        hints = (catalog.get(w["id"]) or {}).get("wikidata_tmdb_tv") or [] if w["platform"] == "netflix" else []
        try:
            known[key] = decide(tm, w, hints, override)
        except Exception as e:  # noqa: BLE001
            log.warning("%s could not be checked: %s", key, repr(e)[:200])
            late.append(key)

    with ThreadPoolExecutor(a.threads) as ex:
        for i, _ in enumerate(ex.map(one, works), 1):
            if i % 250 == 0:
                log.info("%d of %d series checked, %d TMDB reads", i, len(works), tm.calls)

    if index and (not a.platforms or "shahid" in a.platforms):
        before = {w["id"]: w["texts"] for w in shahid_works}
        index_stats.update(si.enrich(shahid_works, index))
        known_ids = {str(json.loads(ln)["id"]) for ln in open(files["shahid"][1], encoding="utf-8")}
        extra = si.new_works(index, known_ids)
        index_stats["new_shows_in_index"] = len(extra)
        fresh = []
        for w in shahid_works:
            w["texts"] = keep_texts(before[w["id"]], wr.clean_work(w))  # Watcher-Data text is never lost
        for w in shahid_untexted:
            # these were left out above (no text of their own), so they have no fingerprint yet
            w["fp"] = fingerprint(w, overrides.get("shahid:" + w["id"]))
        for w in extra:
            stats["shahid"]["series"] += 1
            w["texts"] = wr.clean_work(w)
            w["fp"] = fingerprint(w, overrides.get("shahid:" + w["id"]))
            if w["texts"]:
                fresh.append(w)
        # Watcher-Data shows without text of their own that now have text from the index are looked up too
        fresh += [w for w in shahid_works if w["texts"] and not before[w["id"]]]
        with ThreadPoolExecutor(a.threads) as ex:
            list(ex.map(one, fresh))
        works += [w for w in extra if w["texts"]]
        works += [w for w in fresh if any(w is x for x in shahid_works)]

    # ---- group by TMDB show
    parts, pending, new_netflix, recovered, reasons = [], [], {}, defaultdict(Counter), Counter()
    for w in works:
        p, key = w["platform"], "%s:%s" % (w["platform"], w["id"])
        rec, c = known.get(key), stats[w["platform"]]
        if not rec or rec["fp"] != w["fp"]:
            continue
        if w.get("from_index"):
            index_stats["new_shows_matched"] += bool(rec.get("tv"))
        if rec.get("override"):
            index_stats["override_shows"] += 1
            index_stats["override_with_ready_or_mapped"] += bool(rec.get("ready") or rec.get("mapped"))
        if not rec.get("tv"):
            c["ambiguous" if rec["why"].startswith("ambiguous") else "unmatched"] += bool(w["texts"])
            continue
        if w["texts"]:
            c["matched"] += 1
            c["matched_with_ready_season"] += bool(rec["ready"])
            c["ready_seasons"] += len(rec["ready"])
            c["ready_episodes"] += sum(len(v) for v in rec["ids"].values())
            c["mismatch_shows"] += bool(rec["held"])
            c["mismatch_seasons"] += len(rec["held"])
            c["mismatch_episodes"] += sum(h["platform_episodes"] for h in rec["held"])
        for h in rec["held"]:
            m = (rec.get("mapped") or {}).get(str(h["season"])) or {"rows": []}
            done = {r[0] for r in m["rows"]}
            if done:
                how = "group" if m.get("group") else m["by"]
                got = [sum(bool(x) for i in done for x in items.get(i, ())) for items in w["texts"].values()]
                if any(got):
                    recovered[how].update(seasons=1, episodes=len(done), fields=sum(got), arabic=sum(bool(x) for i in done for x in (w["texts"].get("ar-SA") or {}).get(i, ())))
                    reasons[h["reason"]] += 1
                    c["mapped_seasons"] += 1
                    c["mapped_episodes"] += len(done)
            ids = [e["id"] for s in w["seasons"] if s["number"] == h["season"] for e in s["episodes"] if e["id"] not in done]
            fields = {loc: sum(bool(x) for i in ids for x in items.get(i, ())) for loc, items in w["texts"].items()}
            fields = {k: v for k, v in fields.items() if v}
            if not fields:
                continue
            same = [g for g in rec.get("groups") or [] if g["episodes"] == sum(len(s["episodes"]) for s in w["seasons"])]
            pending.append(dict(h, status="partly_mapped" if done else "episode_mismatch", episodes_mapped=len(done), platform=p, work=w["id"], title=w["titles"].get("en") or w["titles"].get("ar"),
                                title_ar=w["titles"].get("ar"), tmdb_tv=rec["tv"], tmdb_name=rec["name"], tmdb_seasons=rec.get("tmdb_seasons"),
                                platform_seasons={str(s["number"]): len(s["episodes"]) for s in w["seasons"]},
                                fields_held=fields, episode_groups_with_same_count=same, popularity=rec["popularity"]))
        if p == "netflix":
            if w["id"] not in catalog:
                if rec["ready"]:
                    new_netflix[w["id"]] = {"show_id": w["id"], "name_en": w["titles"].get("en") or "", "tv": rec["tv"],
                                            "seasons": sorted(map(int, rec["ready"])), "tmdb_name": rec["name"],
                                            "season_ids": [s["id"] for s in w["seasons"]]}
            elif (records.get("netflix:" + w["id"]) or {}).get("status") in READER_HAS:
                c["already_with_netflix_reader"] += 1
                if rec.get("mapped"):  # the reader leaves seasons with another numbering out
                    texts = {loc: {i: x for i, x in items.items() if i != wr.SHOW} for loc, items in w["texts"].items()}
                    parts.append({"platform": p, "work": w["id"], "tv": rec["tv"], "name": rec["name"], "ready": {}, "counts": {},
                                  "mapped": rec["mapped"], "targets": rec["targets"], "sizes": rec["sizes"], "texts": texts, "rec": rec})
                continue
        if w["texts"]:
            parts.append({"platform": p, "work": w["id"], "tv": rec["tv"], "name": rec["name"], "ready": rec["ids"],
                          "counts": rec["ready"], "texts": w["texts"], "rec": rec, "mapped": rec.get("mapped"),
                          "targets": rec.get("targets"), "sizes": rec.get("sizes")})
    payloads = wr.merge_shows(parts)
    recs = {x["tv"]: x["rec"] for x in parts}
    in_feeder = {r["tv"] for r in records.values() if r.get("tv") and r.get("source") != "watcher"}
    shows, slow = {}, []

    def two(item):
        tv, pl = item
        digest = hashlib.sha256(json.dumps(pl, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]
        was = (old.get("shows") or {}).get(str(tv)) or {}
        if was.get("digest") == digest:
            shows[str(tv)] = was
            return
        todo = None  # not known: the worker finds out
        if time.time() < end:
            try:
                todo = missing_count(tm, pl, recs[tv])
            except Exception as e:  # noqa: BLE001
                log.warning("TMDB %s: what is missing is not known: %s", tv, repr(e)[:200])
        else:
            slow.append(tv)
        shows[str(tv)] = {"digest": digest, "name": pl["name"], "platforms": pl["platforms"], "episodes": len(pl["pairs"]),
                          "popularity": recs[tv]["popularity"], "missing": todo, "enriches": tv in in_feeder}

    with ThreadPoolExecutor(a.threads) as ex:
        list(ex.map(two, sorted(payloads.items(), key=lambda kv: -len(kv[1]["texts"].get("ar-SA") or {}))))
    folder = os.path.join(a.folder, "wt")
    os.makedirs(folder, exist_ok=True)
    keep = {tv for tv, s in shows.items() if s["missing"] != {}}
    for f in os.listdir(folder):
        if f.split(".")[0] not in keep:
            os.remove(os.path.join(folder, f))
    for tv in keep:
        write_gz(os.path.join(folder, tv + ".json.gz"), payloads[int(tv)])
    fields = {loc: [sum((s["missing"] or {}).get(loc, [0, 0])[i] for s in shows.values()) for i in (0, 1)]
              for loc in sorted({x for s in shows.values() for x in s["missing"] or {}})}
    pending.sort(key=lambda x: (-x["popularity"], x["title"] or "", x["season"]))
    totals = {"tmdb_shows": len(shows), "to_feed": len(keep), "to_feed_enriching": sum(shows[k]["enriches"] for k in keep),
              "to_feed_new": sum(not shows[k]["enriches"] for k in keep), "missing_fields": fields,
              "missing_total": sum(map(sum, fields.values())), "pending_seasons": sum(x["status"] == "episode_mismatch" for x in pending),
              "pending_reasons": dict(Counter(x["reason"] for x in pending if x["status"] == "episode_mismatch").most_common()),
              "partly_mapped_seasons": sum(x["status"] == "partly_mapped" for x in pending),
              "recovered": {k: dict(v) for k, v in sorted(recovered.items())}, "recovered_reasons": dict(reasons.most_common()),
              "mapped_episodes": sum(s["episodes"] for s in shows.values()), "new_netflix": len(new_netflix)}
    st.write_json(os.path.join(a.folder, "index.json"), {"version": version, "rules": RULES, "unfinished": len(late) + len(slow), "updated_at": st.iso(st.utcnow()),
                                                         "platforms": {p: dict(c) for p, c in stats.items()}, "totals": totals, "shows": shows,
                                                         "sources": stamp, "shahid_index": dict(index_stats)})
    st.write_json(os.path.join(a.folder, "pending_mismatches.json"), pending)
    st.write_json(os.path.join(a.folder, "new_netflix.json"), new_netflix)
    write_gz(os.path.join(a.folder, "matches.json.gz"), known)
    log.info("prepared: %s", json.dumps({"platforms": {p: dict(c) for p, c in stats.items()}, "totals": totals, "late": len(late)}, ensure_ascii=False))
    return totals


def pull(folder):
    os.makedirs(folder, exist_ok=True)
    r = subprocess.run(["git", "fetch", "-q", "--depth", "1", "origin", st.WATCHER_BRANCH], cwd=ROOT, capture_output=True, text=True)
    if r.returncode:
        return "find remote ref" in r.stderr  # the branch does not exist yet
    data = subprocess.run(["git", "archive", "FETCH_HEAD"], cwd=ROOT, capture_output=True, check=True).stdout
    subprocess.run(["tar", "-x", "-C", folder], input=data, check=True)
    return True


def publish(folder):
    """Replace the branch with one commit of the folder, so its history never grows."""
    gd = subprocess.run(["git", "rev-parse", "--absolute-git-dir"], cwd=ROOT, capture_output=True, text=True, check=True).stdout.strip()
    env = dict(os.environ, GIT_INDEX_FILE=os.path.join(tempfile.mkdtemp(), "index"))

    def run(*args):
        r = subprocess.run(["git", "--git-dir", gd, "--work-tree", ".", *args], cwd=folder, env=env, capture_output=True, text=True, timeout=600)
        if r.returncode:
            raise RuntimeError("git %s: %s" % (args[0], r.stderr[-200:]))
        return r.stdout.strip()

    run("add", "-A", "-f", ".")
    commit = run("-c", "user.name=tmdb-arabic-feeder[bot]", "-c", "user.email=41898282+github-actions[bot]@users.noreply.github.com",
                 "commit-tree", run("write-tree"), "-m", "text: Watcher-Data [skip ci]")
    run("push", "-q", "-f", "origin", "%s:refs/heads/%s" % (commit, st.WATCHER_BRANCH))
    log.info("published %s as %s", st.WATCHER_BRANCH, commit[:10])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--folder", default=os.path.join(ROOT, "watcher-text"), help="copy of the branch watcher-text")
    ap.add_argument("--work", default=os.path.join(ROOT, "work", "watcher"), help="downloads")
    ap.add_argument("--state", default="", help="copy of the state branch (which shows other sources feed)")
    ap.add_argument("--cache", default="", help="file for TMDB answers")
    ap.add_argument("--minutes", type=float, default=30)
    ap.add_argument("--threads", type=int, default=8)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--platforms", default="")
    ap.add_argument("--if-changed", action="store_true")
    ap.add_argument("--pull", action="store_true", help="get the branch first")
    ap.add_argument("--publish", action="store_true")
    ap.add_argument("--local", default="", help="folder with the Watcher-Data files already downloaded (<platform>-texts.jsonl, <platform>-full.jsonl)")
    ap.add_argument("--shahid-index", default="", help="Shahid artwork index database (default: download it)")
    ap.add_argument("--no-shahid-index", action="store_true")
    a = ap.parse_args()
    a.platforms = [x for x in a.platforms.split(",") if x]
    setup_logging()
    if a.pull and not pull(a.folder):
        raise SystemExit("the branch could not be read; nothing changed")
    if build(a) is not None and a.publish:
        publish(a.folder)


if __name__ == "__main__":
    main()
