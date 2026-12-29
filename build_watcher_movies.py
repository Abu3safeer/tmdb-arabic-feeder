#!/usr/bin/env python3
"""Prepare Watcher-Data + Shahid-artwork-index movies for the all-language TMDB feeder.

  python build_watcher_movies.py --folder watcher-text --local work/watcher \
      --shahid-index shahid-index.sqlite --elcinema elcinema.json --cache tmdb.sqlite

Outputs written into --folder (branch watcher-text, alongside existing TV files):
  movies_index.json       what the planner needs: TMDB movie id -> name, popularity, missing, digest
  wm/<tmdb_id>.json.gz    verified cleaned multi-language texts for one worker visit
  movie_matches.json.gz   per-platform match decisions & summary stats
"""
import argparse
import gzip
import hashlib
import json
import logging
import os
import re
import sqlite3
import threading
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor

import requests

from _common import ROOT, setup_logging
from core.state import load_json
from core import langs, mlstate as st, movies as mv, watcher as wr

log = logging.getLogger("sync")
RULES = 1
OVERRIDES = os.path.join(ROOT, "data", "watcher_overrides.json")  # verified platform movie -> TMDB movie ("movies")
API = "https://api.themoviedb.org/3"


def number(v):
    return int(v) if re.fullmatch(r"\d+", str(v if v is not None else "").strip()) else None


def people(rows):
    out = []
    for x in rows or []:
        if isinstance(x, str):
            out.append(x)
        elif isinstance(x, dict):
            names = x.get("names")
            if isinstance(names, dict):
                out.extend(v for v in names.values() if isinstance(v, str) and v)
            elif x.get("name"):
                out.append(x["name"])
    return out


def runtime_minutes(r):
    """Extract movie runtime in minutes from a Watcher-Data full record."""
    for k in ("runtime", "duration"):
        v = r.get(k)
        if isinstance(v, (int, float)) and v > 0:
            # duration > 600 is in seconds (e.g. 5400s -> 90m)
            return int(round(v / 60.0)) if v > 600 else int(round(v))
    return None


def norm_hint_key(s):
    s = (s or "").lower().strip()
    s = re.sub(r"[\u064b-\u065f\u0670]", "", s)
    s = s.replace("أ", "ا").replace("إ", "ا").replace("آ", "ا").replace("ة", "ه").replace("ى", "ي")
    s = re.sub(r"[^\w\u0600-\u06ff]+", " ", s)
    return " ".join(s.split())


def load_elcinema_hints(path):
    """Load elCinema movie imdbId hints keyed by (norm_title, year)."""
    if not path or not os.path.exists(path):
        return {}
    raw = json.load(open(path, encoding="utf-8"))
    works = raw.get("works") if isinstance(raw, dict) else raw
    hints = defaultdict(set)
    for w in works or []:
        if (w.get("type") or "").lower() != "movie":
            continue
        imdb = (w.get("imdbId") or "").strip()
        yr = number(w.get("year"))
        if not imdb or not yr:
            continue
        for k in ("ar", "en"):
            nt = norm_hint_key(w.get(k))
            if nt:
                hints[(nt, yr)].add(imdb)
    return hints


def load_shahid_index_movies(path):
    """Load available=1 MOVIE rows from hfip/Shahid-artwork-index SQLite."""
    if not path or not os.path.exists(path):
        return {}
    con = sqlite3.connect(path)
    con.row_factory = sqlite3.Row
    ppl = defaultdict(lambda: defaultdict(list))
    try:
        for r in con.execute("SELECT title_id, role, name_ar, name_en FROM people"):
            tid = str(r["title_id"])
            role = (r["role"] or "").lower()
            for nm in (r["name_ar"], r["name_en"]):
                if nm:
                    ppl[tid][role].append(nm)
    except sqlite3.OperationalError:
        pass
    out = {}
    for r in con.execute("SELECT * FROM titles WHERE type='MOVIE' AND available=1"):
        tid = str(r["id"])
        titles = {}
        descs = {}
        if r["title_ar"]:
            titles["ar"] = r["title_ar"]
        if r["title_en"]:
            titles["en"] = r["title_en"]
        if r["description_ar"]:
            descs["ar"] = r["description_ar"]
        if r["description_en"]:
            descs["en"] = r["description_en"]
        dialect = r["dialect_ar"] or ""
        arabic = None
        if "مدبلج" in dialect:
            arabic = False
        elif dialect.strip() and not re.search("لا ينطبق|متعدد|الإنجليزية|الفرنسية|الأجنبية", dialect):
            arabic = True
        p = ppl.get(tid, {})
        dur = r["duration"] if "duration" in r.keys() else None
        rt = int(round(dur / 60.0)) if isinstance(dur, (int, float)) and dur > 600 else (int(dur) if isinstance(dur, (int, float)) and dur > 0 else None)
        out[tid] = {
            "platform": "shahid",
            "id": tid,
            "titles": titles,
            "descriptions": descs,
            "year": number(r["year"]),
            "runtime": rt,
            "arabic": arabic,
            "cast": list(p.get("cast", [])) + list(p.get("actor", [])),
            "directors": list(p.get("director", [])),
            "from_index": True,
        }
    con.close()
    return out


def load_platform_movies(platform, texts_path, full_path, si_movies=None, el_hints=None):
    """Load all MOVIE works for one platform, merging Shahid-artwork-index when platform == 'shahid'."""
    el_hints = el_hints or {}
    text = {}
    if os.path.exists(texts_path):
        with open(texts_path, encoding="utf-8") as f:
            for ln in f:
                if not ln.strip():
                    continue
                r = json.loads(ln)
                if r.get("level") == "work":
                    text[str(r["workId"])] = (r.get("titles") or {}, r.get("descriptions") or {})

    seen_ids = set()
    works = []
    with open(full_path, encoding="utf-8") as f:
        for ln in f:
            if not ln.strip():
                continue
            r = json.loads(ln)
            if r.get("type") != "MOVIE":
                continue
            wid = str(r["id"])
            seen_ids.add(wid)
            tt, dd = text.get(wid, ({}, {}))
            titles = dict(tt)
            descs = dict(dd)
            for k, v in (r.get("titles") or {}).items():
                if v and not titles.get(k):
                    titles[k] = v
            for k, v in (r.get("descriptions") or {}).items():
                if v and not descs.get(k):
                    descs[k] = v

            local = r.get("localizedCredits") or {}
            cast = people(r.get("cast")) + [n for v in local.values() for n in (v.get("cast") or [])]
            directors = people(r.get("directors")) + people(r.get("creators"))
            yr = number(r.get("year"))
            rt = runtime_minutes(r)

            dialect = r.get("dialect") or ""
            arabic = None
            if "مدبلج" in dialect:
                arabic = False
            elif dialect.strip() and not re.search("لا ينطبق|متعدد|الإنجليزية|الفرنسية|الأجنبية", dialect):
                arabic = True

            # Enrich Shahid movies from hfip/Shahid-artwork-index
            if platform == "shahid" and si_movies and wid in si_movies:
                si = si_movies[wid]
                for k, v in si["titles"].items():
                    if v and not titles.get(k):
                        titles[k] = v
                for k, v in si["descriptions"].items():
                    if v and not descs.get(k):
                        descs[k] = v
                if not yr and si["year"]:
                    yr = si["year"]
                if not rt and si["runtime"]:
                    rt = si["runtime"]
                if si["cast"]:
                    cast.extend(si["cast"])
                if si["directors"]:
                    directors.extend(si["directors"])

            imdb_hints = set()
            if yr:
                for loc in ("en", "ar"):
                    nt = norm_hint_key(titles.get(loc))
                    if nt:
                        for y_off in (0, -1, 1):
                            if (nt, yr + y_off) in el_hints:
                                imdb_hints |= el_hints[(nt, yr + y_off)]

            works.append({
                "platform": platform,
                "id": wid,
                "titles": titles,
                "descriptions": descs,
                "year": yr,
                "runtime": rt,
                "arabic": arabic,
                "cast": cast,
                "directors": directors,
                "imdb_hints": imdb_hints,
            })

    # Add any net-new Shahid-artwork-index movies not in Watcher-Data
    if platform == "shahid" and si_movies:
        for wid, si in si_movies.items():
            if wid in seen_ids:
                continue
            imdb_hints = set()
            if si["year"]:
                for loc in ("en", "ar"):
                    nt = norm_hint_key(si["titles"].get(loc))
                    if nt and (nt, si["year"]) in el_hints:
                        imdb_hints |= el_hints[(nt, si["year"])]
            si_copy = dict(si, imdb_hints=imdb_hints)
            works.append(si_copy)
    return works


# ------------------------------------------------------------------ TMDB Reader with SQLite cache
class MovieReader:
    def __init__(self, key, cache_path="", rate=25.0):
        self.key = key.strip()
        self.rate = rate
        self._lock = threading.Lock()
        self._next = 0.0
        self._tl = threading.local()
        self._db_lock = threading.Lock()
        self._db = None
        if cache_path:
            os.makedirs(os.path.dirname(cache_path) or ".", exist_ok=True)
            self._db = sqlite3.connect(cache_path, check_same_thread=False)
            self._db.execute("CREATE TABLE IF NOT EXISTS c (k TEXT PRIMARY KEY, v TEXT)")
            self._db.commit()
        self.api_calls = 0

    def _session(self):
        if not hasattr(self._tl, "s"):
            self._tl.s = requests.Session()
        return self._tl.s

    def _pace(self):
        with self._lock:
            now = time.monotonic()
            wait = self._next - now
            if wait > 0:
                self._next += 1.0 / self.rate
            else:
                self._next = now + 1.0 / self.rate
        if wait > 0:
            time.sleep(wait)

    def get(self, path, use_cache=True, **params):
        ck = "mv:" + path + "?" + "&".join("%s=%s" % (k, v) for k, v in sorted(params.items()))
        if use_cache and self._db is not None:
            with self._db_lock:
                row = self._db.execute("SELECT v FROM c WHERE k=?", (ck,)).fetchone()
            if row is not None:
                return json.loads(row[0])

        headers = {"Accept": "application/json"}
        p = dict(params)
        if self.key.startswith("eyJ"):
            headers["Authorization"] = "Bearer " + self.key
        else:
            p["api_key"] = self.key

        data = None
        for attempt in range(5):
            self._pace()
            try:
                r = self._session().get(API + path, params=p, headers=headers, timeout=25)
                self.api_calls += 1
            except (requests.ConnectionError, requests.Timeout):
                if attempt == 4:
                    return None
                time.sleep(1.5 * (attempt + 1))
                continue
            if r.status_code == 429:
                ra = int(r.headers.get("Retry-After", "2"))
                time.sleep(min(ra + 1, 10))
                continue
            if r.status_code == 404:
                data = None
                break
            if r.status_code >= 500:
                time.sleep(2 * (attempt + 1))
                continue
            r.raise_for_status()
            data = r.json()
            break

        if use_cache and self._db is not None:
            with self._db_lock:
                self._db.execute("INSERT OR REPLACE INTO c VALUES (?,?)", (ck, json.dumps(data, ensure_ascii=False)))
                if self.api_calls % 200 == 0:
                    self._db.commit()
        return data

    def commit(self):
        if self._db is not None:
            with self._db_lock:
                self._db.commit()

    def movie_full(self, movie_id):
        """Fetch movie details + translations + alternative_titles + credits + external_ids in 1 call."""
        return self.get(
            "/movie/%s" % movie_id,
            language="en-US",
            append_to_response="translations,alternative_titles,credits,external_ids",
        )

    def search_movie(self, query, year=None):
        p = {"query": query, "include_adult": "false", "language": "en-US", "page": 1}
        if year:
            p["year"] = year
        d = self.get("/search/movie", **p) or {}
        return d.get("results") or []

    def find_imdb(self, imdb_id):
        d = self.get("/find/%s" % imdb_id, external_source="imdb_id") or {}
        return d.get("movie_results") or []


def trim_movie(d):
    """Extract normalized TMDB movie record for movie_identity()."""
    if not d or not d.get("id"):
        return None
    titles = [d.get("title"), d.get("original_title")]
    overviews = {}
    if d.get("overview"):
        overviews["en"] = d["overview"]
    for t in (d.get("translations") or {}).get("translations") or []:
        iso = t.get("iso_639_1") or ""
        td = t.get("data") or {}
        if td.get("title"):
            titles.append(td["title"])
        if td.get("overview") and iso not in overviews:
            overviews[iso] = td["overview"]
    for alt in (d.get("alternative_titles") or {}).get("titles") or []:
        if alt.get("title"):
            titles.append(alt["title"])
    credits = d.get("credits") or {}
    cast = [c["name"] for c in (credits.get("cast") or [])[:25] if c.get("name")]
    directors = [c["name"] for c in (credits.get("crew") or []) if c.get("job") == "Director" and c.get("name")]
    rel = (d.get("release_date") or "")[:4]
    imdb_id = d.get("imdb_id") or (d.get("external_ids") or {}).get("imdb_id")
    return {
        "id": int(d["id"]),
        "name": d.get("title") or d.get("original_title") or "",
        "original_language": d.get("original_language") or "",
        "language": d.get("original_language") or "",
        "titles": [t for t in titles if t],
        "year": int(rel) if rel.isdigit() else None,
        "runtime": d.get("runtime") if isinstance(d.get("runtime"), int) and d["runtime"] > 0 else None,
        "cast": cast,
        "directors": directors,
        "overviews": overviews,
        "imdb_id": imdb_id,
        "popularity": float(d.get("popularity") or 0.0),
        "translations_payload": d.get("translations") or {"translations": []},
    }


def match_one_movie(reader, work):
    """Find & strictly verify TMDB movie for one platform work.
    Returns (tm_record | None, status, note, via_elcinema)."""
    cand_ids = []
    seen = set()
    imdb_cand_ids = set()

    # 1. elCinema imdbId hints first (fast O(1) lookup via /find/{imdb_id})
    for imdb_id in sorted(work.get("imdb_hints") or ()):
        for m in reader.find_imdb(imdb_id):
            mid = m.get("id")
            if mid and mid not in seen:
                seen.add(mid)
                cand_ids.append(mid)
                imdb_cand_ids.add(mid)

    # 2. Search TMDB by English title, then Arabic title
    wy = work.get("year")
    queries = []
    for loc in ("en", "ar", "fr"):
        t = (work.get("titles") or {}).get(loc)
        if t and t.strip() and t.strip() not in queries:
            queries.append(t.strip())

    # If IMDb hint already yielded a candidate, check it first before burning search calls!
    if cand_ids:
        cands = []
        for mid in cand_ids[:3]:
            tm = trim_movie(reader.movie_full(mid))
            if tm:
                cands.append(tm)
        picked, status, note = mv.pick_movie_candidate(work, cands)
        if picked is not None:
            return picked, status, note, (picked["id"] in imdb_cand_ids)

    # Otherwise search by title (+ year, then without year if empty)
    for q in queries[:2]:
        results = reader.search_movie(q, year=wy) if wy else reader.search_movie(q)
        if not results and wy:
            results = reader.search_movie(q)
        for m in results[:6]:
            mid = m.get("id")
            if not mid or mid in seen:
                continue
            rel = (m.get("release_date") or "")[:4]
            my = int(rel) if rel.isdigit() else None
            if wy and my and abs(wy - my) > 3:
                continue
            seen.add(mid)
            cand_ids.append(mid)
            if len(cand_ids) >= 5:
                break
        if len(cand_ids) >= 5:
            break

    if not cand_ids:
        return None, "unmatched", "no search candidates", False

    cands = []
    for mid in cand_ids[:5]:
        tm = trim_movie(reader.movie_full(mid))
        if tm:
            cands.append(tm)
    picked, status, note = mv.pick_movie_candidate(work, cands)
    via_el = bool(picked and picked["id"] in imdb_cand_ids)
    return picked, status, note, via_el


def write_gz(path, data):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    raw = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    with open(path, "wb") as f:
        f.write(gzip.compress(raw, mtime=0))


def load_movie_overrides(path=OVERRIDES):
    """Verified links platform:work -> TMDB movie id, for movies the automatic matcher left unmatched or ambiguous."""
    out = {}
    for k, v in (load_json(path, {}).get("movies") or {}).items():
        mid = number(v.get("movie") if isinstance(v, dict) else v)
        if mid:
            out[k] = mid
    return out


def build(a):
    key = os.environ.get("TMDB_API_KEY", "")
    if not key:
        raise SystemExit("TMDB_API_KEY not set")

    el_hints = load_elcinema_hints(a.elcinema)
    si_movies = load_shahid_index_movies(a.shahid_index)
    log.info("Loaded elCinema movie hint keys: %d, Shahid-artwork-index movies: %d", len(el_hints), len(si_movies))

    platforms = a.platforms or list(mv.PLATFORMS)
    all_works = []
    plat_stats = {}
    for p in platforms:
        tp = os.path.join(a.local, "%s-texts.jsonl" % p)
        fp = os.path.join(a.local, "%s-full.jsonl" % p)
        works = load_platform_movies(p, tp, fp, si_movies=si_movies if p == "shahid" else None, el_hints=el_hints)
        if a.limit:
            works = works[:a.limit]
        plat_stats[p] = Counter(movies=len(works))
        for w in works:
            cleaned, _ = mv.clean_movie_work(w)
            w["cleaned"] = cleaned
            if cleaned:
                plat_stats[p]["with_text"] += 1
            if "ar-SA" in cleaned:
                plat_stats[p]["with_arabic"] += 1
        all_works.extend(works)
    log.info("Total movies loaded: %d (with clean text: %d)", len(all_works), sum(1 for w in all_works if w["cleaned"]))

    reader = MovieReader(key, cache_path=a.cache, rate=a.rate)
    t0 = time.time()
    done = 0
    done_lock = threading.Lock()
    matches_out = {}
    by_tmdb = defaultdict(list)
    tmdb_meta = {}
    via_elcinema_count = 0
    override_count = 0
    overrides = load_movie_overrides()

    def process(w):
        nonlocal done, via_elcinema_count, override_count
        if not w["cleaned"]:
            return w, None, "no_text", "no usable text", False
        tm, status, note, via_el = match_one_movie(reader, w)
        link = overrides.get("%s:%s" % (w["platform"], w["id"]))
        if link and tm is None:
            # a verified link is used only where the matcher itself found nothing certain
            got = trim_movie(reader.movie_full(link))
            if got:
                tm, status, note, via_el = got, "matched", "verified override: TMDB %d" % link, False
                with done_lock:
                    override_count += 1
        with done_lock:
            done += 1
            if via_el:
                via_elcinema_count += 1
            if done % 1000 == 0:
                log.info("Matched %d/%d movies (%.0fs, %d API calls)", done, len(all_works), time.time() - t0, reader.api_calls)
        return w, tm, status, note, via_el

    with ThreadPoolExecutor(max_workers=a.threads) as ex:
        for w, tm, status, note, via_el in ex.map(process, all_works):
            p = w["platform"]
            key_id = "%s:%s" % (p, w["id"])
            plat_stats[p][status] += 1
            if via_el:
                plat_stats[p]["via_elcinema"] += 1
            rec = {"status": status, "note": note}
            if tm is not None:
                rec["tmdb"] = tm["id"]
                if via_el:
                    rec["via_elcinema"] = True
                if note.startswith("verified override"):
                    rec["override"] = True
                    plat_stats[p]["override"] += 1
                by_tmdb[tm["id"]].append({"platform": p, "id": w["id"], "texts": w["cleaned"]})
                tmdb_meta[tm["id"]] = tm
            matches_out[key_id] = rec

    reader.commit()
    log.info("Matching finished in %.1fs (%d API calls). Unique TMDB movies matched: %d (via elCinema: %d)",
             time.time() - t0, reader.api_calls, len(by_tmdb), via_elcinema_count)

    # Merge multi-platform texts and compute exact live TMDB gaps
    wm_dir = os.path.join(a.folder, "wm")
    os.makedirs(wm_dir, exist_ok=True)
    # Remove stale wm/*.json.gz files if rebuilding
    for fn in os.listdir(wm_dir):
        if fn.endswith(".json.gz"):
            os.remove(os.path.join(wm_dir, fn))

    index_movies = {}
    ar_titles = ar_overviews = all_titles = all_overviews = 0
    ready_movies = 0

    for mid, parts in sorted(by_tmdb.items()):
        tm = tmdb_meta[mid]
        merged = mv.merge_movies(parts)
        missing_plans = mv.movie_missing_items(
            {"id": mid, "original_language": tm["original_language"]},
            tm["translations_payload"],
            merged,
        )
        missing_counts = {}
        for code, plans in missing_plans.items():
            f = plans[0]["fields"]
            missing_counts[code] = len(f)
            if "title" in f:
                all_titles += 1
                if code == "ar-SA":
                    ar_titles += 1
            if "overview" in f:
                all_overviews += 1
                if code == "ar-SA":
                    ar_overviews += 1

        if not missing_counts:
            continue
        ready_movies += 1
        payload = {
            "movie": mid,
            "name": tm["name"],
            "original_language": tm["original_language"],
            "platforms": sorted({p["platform"] for p in parts}),
            "texts": merged,
        }
        digest = hashlib.sha256(json.dumps(merged, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()[:16]
        write_gz(os.path.join(wm_dir, "%s.json.gz" % mid), payload)
        index_movies[str(mid)] = {
            "name": tm["name"],
            "popularity": round(tm["popularity"], 1),
            "missing": missing_counts,
            "digest": digest,
        }

    summary_stats = {
        "total_inspected": len(all_works),
        "shahid_index_movies": len(si_movies),
        "unique_tmdb_matched": len(by_tmdb),
        "platform_matched": sum(s["matched"] for s in plat_stats.values()),
        "via_elcinema": via_elcinema_count,
        "override": override_count,
        "ready_movies": ready_movies,
        "ar_titles": ar_titles,
        "ar_overviews": ar_overviews,
        "ar_fields": ar_titles + ar_overviews,
        "all_titles": all_titles,
        "all_overviews": all_overviews,
        "all_fields": all_titles + all_overviews,
    }
    index_doc = {
        "built_at": st.iso(st.utcnow()),
        "rules": RULES,
        "summary": summary_stats,
        "platforms": {p: dict(s) for p, s in plat_stats.items()},
        "movies": index_movies,
    }
    st.write_json(os.path.join(a.folder, "movies_index.json"), index_doc)
    write_gz(os.path.join(a.folder, "movie_matches.json.gz"), matches_out)
    log.info("SUMMARY: %s", json.dumps(summary_stats, ensure_ascii=False))
    return summary_stats


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--folder", required=True, help="checkout of watcher-text branch")
    ap.add_argument("--local", required=True, help="folder with <platform>-texts.jsonl and <platform>-full.jsonl")
    ap.add_argument("--shahid-index", default="", help="path to shahid-index.sqlite")
    ap.add_argument("--elcinema", default="", help="path to elCinema JSON database")
    ap.add_argument("--cache", default="", help="SQLite cache for TMDB API responses")
    ap.add_argument("--threads", type=int, default=16)
    ap.add_argument("--rate", type=float, default=25.0)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--platforms", default="")
    a = ap.parse_args()
    a.platforms = [x for x in a.platforms.split(",") if x]
    setup_logging()
    build(a)


if __name__ == "__main__":
    main()
