#!/usr/bin/env python3
"""Build VERIFIED episode maps for EVERY Arabic Crunchyroll series (read-only everywhere).

  python build_all_crunchyroll_plans.py [--workers 6] [--limit N] [--only ID,ID] [--redo]

For each series in data/cr_series_catalog.json that has Arabic subtitles/description:
  1. Crunchyroll seasons + episodes (ar-SA; en-US titles too, for title verification). Dub copies of a
     season are dropped (season version with original=False), so one entry per episode.
  2. Conservative TMDB show match (Animation genre required, name similarity >= 0.90 with launch-year
     check, ties -> unmatched). Uncertain shows -> state/unmatched_shows.json (never planned).
  3. TMDB seasons in en-US (names/air dates for verification) + ar-SA (what Arabic already exists):
     one call per season and language, not one per episode.
  4. Episodes matched by air date (+-2 days) then verified by English title / number (core.planner.verify).
     Ambiguous -> needs_review, no candidate -> unmatched. Only verified, still-missing Arabic
     title/overview go to "entries". OVA/specials skipped.
  5. plans/crunchyroll/<slug>.json written only when >= 1 entry; plans/crunchyroll_index.json lists them.
  6. Shows whose main Arabic title is missing on TMDB -> state/missing_show_titles.json.
Progress is saved in state/plan_build_progress.json (resumable). Raw caches live in work/ (not committed).
"""
import argparse
import json
import logging
import os
import re
import threading
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from difflib import SequenceMatcher

import requests

from _common import ROOT, setup_logging
from core import matching
from core.engine import FINAL, load_synced
from core.planner import PLAN_VERSION, title_similarity, verify
from core.state import load_json, save_json
from core.textclean import ARABIC_LETTER, normalize_name, usable_overview, usable_title
from core.tmdb_api import fields_to_fill
from sources.crunchyroll import BASE, UA, _norm_cms

log = logging.getLogger("sync")
CATALOG = os.path.join(ROOT, "data", "cr_series_catalog.json")
OVERRIDES = os.path.join(ROOT, "data", "show_overrides.json")
PLAN_DIR = os.path.join(ROOT, "plans", "crunchyroll")
INDEX = os.path.join(ROOT, "plans", "crunchyroll_index.json")
PROGRESS = os.path.join(ROOT, "state", "plan_build_progress.json")
MISSING = os.path.join(ROOT, "state", "missing_show_titles.json")
UNMATCHED = os.path.join(ROOT, "state", "unmatched_shows.json")
WORK = os.path.join(ROOT, "work")
SKIP_IDS = {"GRE50KV36"}  # Black Clover: done by plans/black_clover.json
AR_LOCALES = {"ar-SA", "ar-ME", "ar"}
TMDB_API = "https://api.themoviedb.org/3"
LANG = "ar-SA"
lock = threading.Lock()
tl = threading.local()


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def has_ar(t):
    return bool(ARABIC_LETTER.search(t or ""))


def cache_get(kind, key):
    p = os.path.join(WORK, kind, re.sub(r"[^\w.-]+", "_", key)[:150] + ".json")
    if os.path.exists(p):
        try:
            with open(p, encoding="utf-8") as f:
                return True, json.load(f)
        except ValueError:
            pass
    return False, None


def cache_put(kind, key, data):
    d = os.path.join(WORK, kind)
    os.makedirs(d, exist_ok=True)
    p = os.path.join(d, re.sub(r"[^\w.-]+", "_", key)[:150] + ".json")
    tmp = p + ".%s.tmp" % threading.get_ident()
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(tmp, p)


# ------------------------------------------------------------------ Crunchyroll (anonymous, read-only)
class CR:
    def __init__(self):
        self.s = requests.Session()
        self.s.headers["User-Agent"] = UA
        self.tok, self.t = None, 0

    def _send(self, method, url, **kw):
        """One request. A dropped connection or a timeout is tried again on a new connection."""
        for wait in (3, 10, 30, None):
            try:
                return self.s.request(method, url, timeout=30, **kw)
            except (requests.ConnectionError, requests.Timeout):
                if wait is None:
                    raise
                self.s.close()  # drops the pooled connections; the session stays usable
                time.sleep(wait)

    def login(self):
        import base64
        import uuid
        basic = base64.b64encode(b"cr_web:").decode()
        for i in range(6):
            r = self._send("POST", BASE + "/auth/v1/token", headers={"Authorization": "Basic " + basic},
                            data={"grant_type": "client_id", "device_id": str(uuid.uuid4()), "device_type": "Chrome on Windows"})
            if r.status_code == 200:
                self.tok, self.t = r.json()["access_token"], time.time()
                return
            time.sleep(5 * (i + 1))
        raise RuntimeError("Crunchyroll token HTTP %s" % r.status_code)

    def get(self, path, **params):
        for i in range(7):
            if not self.tok or time.time() - self.t > 240:
                self.login()
            r = self._send("GET", BASE + path, params=params, headers={"Authorization": "Bearer " + self.tok})
            if r.status_code == 401:
                self.tok = None
                continue
            if r.status_code == 404:
                return {}
            if r.status_code == 429 or r.status_code >= 500:
                time.sleep(min(60, 4 * 2 ** i))
                continue
            r.raise_for_status()
            return r.json()
        raise RuntimeError("Crunchyroll kept failing for %s" % path)


def cr():
    if not hasattr(tl, "cr"):
        tl.cr = CR()
    return tl.cr


def cr_seasons(sid):
    ok, v = cache_get("cr_seasons", sid)
    if ok:
        return v
    data = cr().get("/content/v2/cms/series/%s/seasons" % sid, locale=LANG).get("data") or []
    keep = []
    for se in data:
        own = [v for v in se.get("versions") or [] if v.get("guid") == se.get("id")]
        if own and own[0].get("original") is False:
            continue  # dubbed copy of another season
        keep.append({k: se.get(k) for k in ("id", "title", "season_number", "audio_locale", "is_special")})
    cache_put("cr_seasons", sid, keep)
    return keep


def cr_episodes(sid, seasons, locale):
    ok, v = cache_get("cr_eps_" + locale, sid)
    if ok:
        return v
    out = []
    for se in seasons:
        data = cr().get("/content/v2/cms/seasons/%s/episodes" % se["id"], locale=locale).get("data") or []
        out.extend(_norm_cms(it, se) for it in data)
    seen, uniq = set(), []
    for e in out:
        if e["cr_id"] in seen:
            continue
        seen.add(e["cr_id"])
        uniq.append(e)
    cache_put("cr_eps_" + locale, sid, uniq)
    return uniq


# ------------------------------------------------------------------ TMDB (API, read-only)
def tm(path, cache_kind=None, **params):
    if cache_kind:
        ok, v = cache_get(cache_kind, path + "?" + "&".join("%s=%s" % kv for kv in sorted(params.items())))
        if ok:
            return v
    if not hasattr(tl, "tm"):
        tl.tm = requests.Session()
    p = dict(params, api_key=os.environ["TMDB_API_KEY"])
    for i in range(7):
        try:
            r = tl.tm.get(TMDB_API + path, params=p, timeout=30)
        except requests.RequestException:
            time.sleep(3 * (i + 1))
            continue
        if r.status_code == 429 or r.status_code >= 500:
            time.sleep(int(r.headers.get("Retry-After", "2")) + 2 * i)
            continue
        if r.status_code == 404:
            data = None
            break
        r.raise_for_status()
        data = r.json()
        break
    else:
        raise RuntimeError("TMDB kept failing for %s" % path)
    if cache_kind:
        cache_put(cache_kind, path + "?" + "&".join("%s=%s" % kv for kv in sorted(params.items())), data)
    return data


def _sim(a, b):
    a, b = normalize_name(a), normalize_name(b)
    return SequenceMatcher(None, a, b).ratio() if a and b else 0.0


def _year(s):
    try:
        return int(str(s)[:4])
    except (TypeError, ValueError):
        return None


def match_show(series, overrides):
    """Return (tmdb_id, info) or (None, info). Conservative: ties / weak matches stay unmatched."""
    sid = series["id"]
    if sid in overrides:
        return int(overrides[sid]), {"method": "override"}
    title = series.get("title") or ""
    if has_ar(title):
        title = (series.get("slug") or "").replace("-", " ")
    qs, _ = matching.search_queries(title, series.get("slug", ""))
    cy = series.get("series_launch_year")
    cands = {}
    for q in qs[:4]:
        for c in (tm("/search/tv", "tmdb_search", query=q, include_adult="false", language="en-US", page=1) or {}).get("results") or []:
            if 16 not in (c.get("genre_ids") or []):
                continue
            sim = max(_sim(title, c.get("name")), _sim(title, c.get("original_name")),
                      _sim(series.get("slug", "").replace("-", " "), c.get("name")))
            if c["id"] not in cands or sim > cands[c["id"]][0]:
                cands[c["id"]] = (sim, c)
    good = []
    for sim, c in cands.values():
        if sim < 0.90:
            continue
        ty = _year(c.get("first_air_date"))
        ydiff = abs(ty - cy) if (ty and cy) else None
        if ydiff is not None and ydiff > 1 and sim < 0.999:
            continue  # similar name but a different era: different show
        good.append((sim, ydiff, c))
    best = sorted(cands.values(), key=lambda x: -x[0])[:3]
    info = {"candidates": [{"id": c["id"], "name": c.get("name"), "first_air_date": c.get("first_air_date"),
                            "sim": round(s, 3)} for s, c in best]}
    if not good:
        info["reason"] = "no Animation TMDB show with name similarity >= 0.90 (+ year check)"
        return None, info
    # prefer exact names, then the closest launch year
    good.sort(key=lambda g: (-round(g[0], 3), g[1] if g[1] is not None else 9))
    top = good[0]
    if top[1] is not None and top[1] > 1:
        # exact name but year far off: accept only if it is the only exact candidate
        if len([g for g in good if g[0] >= 0.999]) > 1 or (cy and top[1] > 3):
            info["reason"] = "name matches but launch year differs (%s vs %s)" % (cy, top[2].get("first_air_date"))
            return None, info
    rivals = [g for g in good[1:] if round(g[0], 3) == round(top[0], 3) and g[1] == top[1]]
    if rivals:
        info["reason"] = "several TMDB shows tie: %s" % ([top[2]["id"]] + [r[2]["id"] for r in rivals])
        return None, info
    info.update(method="search", sim=round(top[0], 3), year_diff=top[1])
    return top[2]["id"], info


def tmdb_show(tv_id):
    tv = tm("/tv/%s" % tv_id, "tmdb_tv", language="en-US") or {}
    eps = []
    for s in tv.get("seasons") or []:
        n = s.get("season_number") or 0
        if n <= 0:
            continue
        en = tm("/tv/%s/season/%s" % (tv_id, n), "tmdb_season_en", language="en-US") or {}
        ar = tm("/tv/%s/season/%s" % (tv_id, n), None, language=LANG) or {}  # live: what Arabic exists now
        ar_by = {e.get("episode_number"): e for e in ar.get("episodes") or []}
        for e in en.get("episodes") or []:
            a = ar_by.get(e.get("episode_number")) or {}
            name_ar = a.get("name") or ""
            ov_ar = a.get("overview") or ""
            e = dict(e, ar_name=name_ar if has_ar(name_ar) else "", ar_overview=ov_ar if has_ar(ov_ar) else "")
            eps.append(e)
    return tv, eps


def show_title_record(tv_id, tv, series):
    tr = tm("/tv/%s/translations" % tv_id, None) or {}
    cur = ""
    for pref in (("ar", "SA"), ("ar", None)):
        for t in tr.get("translations") or []:
            if t.get("iso_639_1") == pref[0] and (pref[1] is None or t.get("iso_3166_1") == pref[1]):
                nm = ((t.get("data") or {}).get("name") or "").strip()
                if nm and has_ar(nm):
                    cur = nm
                    break
        if cur:
            break
    if cur:
        return None
    sid, slug = series["id"], series.get("slug", "")
    return {"tmdb_tv": tv_id, "tmdb_url": "https://www.themoviedb.org/tv/%s" % tv_id,
            "tmdb_edit_url": "https://www.themoviedb.org/tv/%s/edit?active_nav_item=translations" % tv_id,
            "en_title": tv.get("name") or "", "ar_title_current": "",
            "cr_series_id": sid, "cr_slug": slug,
            "cr_url": "https://www.crunchyroll.com/ar/series/%s/%s" % (sid, slug),
            "cr_ar_title": series.get("title") if has_ar(series.get("title")) else ""}


# ------------------------------------------------------------------ per show
def cross_check(src, te, tm_eps, abs_index):
    """Extra safety on top of core.planner.verify (catches TMDB lists whose dates are shifted).
    - another TMDB episode whose English title fits clearly better -> needs_review
    - number differs: English titles must agree strongly (>= 0.85), or, without a usable English
      title, the Crunchyroll number must equal TMDB's absolute episode number."""
    sim = title_similarity(src.get("title_en"), te.get("name"))
    same_num = te.get("episode_number") == src.get("episode_number")
    if sim is not None:
        best_other = 0.0
        for o in tm_eps:
            if o is te:
                continue
            s2 = title_similarity(src.get("title_en"), o.get("name"))
            if s2 is not None and s2 > best_other:
                best_other = s2
        if best_other >= 0.8 and best_other > sim + 0.05:
            return "needs_review", ["better_title_elsewhere=%.2f" % best_other]
        if not same_num and sim < 0.85:
            return "needs_review", ["number_diff_and_title_not_strong"]
        return "verified", []
    if same_num:
        return "verified", []
    if abs_index.get((te.get("season_number"), te.get("episode_number"))) == src.get("episode_number"):
        return "verified", ["absolute_number_agrees"]
    return "needs_review", ["number_diff_without_title_check"]


def plan_series(series, tv_id, tv, tm_eps, eps, eps_en, synced):
    slug = series.get("slug") or series["id"]
    en_by_id = {e.get("cr_id"): e for e in eps_en or []}
    plan = {"version": PLAN_VERSION, "name": slug, "source": "crunchyroll", "series_id": series["id"],
            "series_slug": slug, "series_title": series.get("title"), "tmdb_tv": tv_id,
            "tmdb_name": tv.get("name"), "tmdb_popularity": tv.get("popularity"), "lang": LANG,
            "built_at": now(), "stats": {}, "entries": [], "needs_review": [], "unmatched": [],
            "already_done": 0, "specials_skipped": [], "canon_map": ""}
    regular = []
    for e in eps:
        if matching.is_special(e):
            plan["specials_skipped"].append({"cr_episode_id": e.get("cr_id"), "cr_label": e.get("episode_label"),
                                             "season_title": e.get("season_title"), "air_date": e.get("air_date")})
        else:
            regular.append(e)
    regular.sort(key=lambda e: (e.get("air_date") or "", e.get("season_number") or 0, e.get("episode_number") or 0))
    taken, no_text = {}, 0
    ordered = sorted(tm_eps, key=lambda x: (x.get("season_number") or 0, x.get("episode_number") or 0))
    abs_index = {(x.get("season_number"), x.get("episode_number")): i + 1 for i, x in enumerate(ordered)}
    for e in regular:
        title, ov = usable_title(e.get("title")), usable_overview(e.get("description"))
        if not title and not ov:
            no_text += 1
            continue
        en = en_by_id.get(e.get("cr_id")) or {}
        src = dict(e, title_en=en.get("title") or "")
        base = {"cr_episode_id": e.get("cr_id"), "cr_season": e.get("season_number"),
                "cr_episode": e.get("episode_number"), "cr_label": e.get("episode_label"),
                "cr_air_date": e.get("air_date"), "cr_title_en": src["title_en"]}
        method, te = matching.match_episode(tm_eps, e.get("season_number"), e.get("episode_number"), e.get("air_date"), 2)
        if not method:
            plan["unmatched"].append(dict(base, reason=te, ar_name=title))
            continue
        verdict, reasons = verify(src, te, method)
        if verdict == "verified":
            verdict, extra = cross_check(src, te, tm_eps, abs_index)
            reasons = reasons + extra
        s, n = te["season_number"], te["episode_number"]
        entry = dict(base, tmdb_tv=tv_id, season=s, episode=n, tmdb_air_date=te.get("air_date"),
                     tmdb_name_en=te.get("name"), ar_name=title, ar_overview=ov, match_method=method,
                     verification=reasons, canon=None)
        key = "%s:%s:%s:%s" % (tv_id, s, n, LANG)
        if key in taken:
            entry["reason"] = "two Crunchyroll episodes map to the same TMDB episode (%s)" % taken[key]
            plan["needs_review"].append(entry)
            continue
        taken[key] = e.get("cr_id")
        if ((synced.get("episodes") or {}).get(key) or {}).get("status") in FINAL:
            plan["already_done"] += 1
            continue
        if verdict != "verified":
            entry["reason"] = "match not confirmed by air date + title/number"
            plan["needs_review"].append(entry)
            continue
        f = fields_to_fill((te.get("ar_name") or "", te.get("ar_overview") or ""), title, ov)
        if not f:
            plan["already_done"] += 1
            continue
        entry["fill"] = sorted(f)
        if "name" not in f:
            entry["ar_name"] = ""
        if "overview" not in f:
            entry["ar_overview"] = ""
        plan["entries"].append(entry)
    # an episode that became needs_review because of a duplicate must not stay in entries either
    dup_keys = {"%s:%s:%s" % (x["tmdb_tv"], x["season"], x["episode"]) for x in plan["needs_review"] if "two Crunchyroll" in x.get("reason", "")}
    if dup_keys:
        keep = []
        for x in plan["entries"]:
            if "%s:%s:%s" % (x["tmdb_tv"], x["season"], x["episode"]) in dup_keys:
                plan["needs_review"].append(dict(x, reason="TMDB episode claimed by two Crunchyroll episodes"))
            else:
                keep.append(x)
        plan["entries"] = keep
    plan["entries"].sort(key=lambda x: (x["season"], x["episode"]))
    plan["stats"] = {"to_fill": len(plan["entries"]), "needs_review": len(plan["needs_review"]),
                     "unmatched": len(plan["unmatched"]), "already_done": plan["already_done"],
                     "no_arabic_text": no_text, "specials_skipped": len(plan["specials_skipped"])}
    return plan


def process(series, overrides, synced):
    sid = series["id"]
    seasons = cr_seasons(sid)
    eps = cr_episodes(sid, seasons, LANG)
    usable = [e for e in eps if not matching.is_special(e) and (usable_title(e.get("title")) or usable_overview(e.get("description")))]
    tv_id, info = match_show(series, overrides)
    rec = {"title": series.get("title"), "slug": series.get("slug"), "cr_episodes": len(eps),
           "cr_arabic_episodes": len(usable), "at": now()}
    if not tv_id:
        rec.update(status="unmatched", match=info)
        return rec, None, None
    tv, tm_eps = tmdb_show(tv_id)
    rec.update(tmdb_tv=tv_id, tmdb_name=tv.get("name"), match=info)
    missing = show_title_record(tv_id, tv, series)
    if not usable:
        rec.update(status="no_arabic_episodes", to_fill=0)
        return rec, None, missing
    eps_en = cr_episodes(sid, seasons, "en-US")
    plan = plan_series(series, tv_id, tv, tm_eps, eps, eps_en, synced)
    rec.update(status="planned", stats=plan["stats"], to_fill=plan["stats"]["to_fill"])
    if plan["entries"]:
        rec["plan"] = "plans/crunchyroll/%s.json" % plan["name"]
    return rec, plan, missing


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--only", default="")
    ap.add_argument("--redo", action="store_true", help="re-process shows already in the progress file")
    a = ap.parse_args()
    setup_logging()
    if not os.environ.get("TMDB_API_KEY"):
        raise SystemExit("TMDB_API_KEY is not set")
    cat = load_json(CATALOG, {}).get("series") or []
    series = [s for s in cat if s["id"] not in SKIP_IDS and
              (AR_LOCALES & set(s.get("subtitle_locales") or []) or s.get("description_is_arabic"))]
    if a.only:
        ids = set(a.only.split(","))
        series = [s for s in series if s["id"] in ids]
    progress = load_json(PROGRESS, {"series": {}})
    progress.setdefault("series", {})
    missing_all = load_json(MISSING, {"shows": {}})
    missing_all.setdefault("shows", {})
    todo = [s for s in series if a.redo or a.only or (progress["series"].get(s["id"]) or {}).get("status") in (None, "error")]
    if a.limit:
        todo = todo[:a.limit]
    log.info("Arabic Crunchyroll series: %d, to process now: %d", len(series), len(todo))
    overrides = load_json(OVERRIDES, {})
    synced = load_synced()
    os.makedirs(PLAN_DIR, exist_ok=True)
    done = 0

    def flush():
        save_json(PROGRESS, progress)
        missing_all["count"] = len(missing_all["shows"])
        missing_all["updated_at"] = now()
        save_json(MISSING, missing_all)

    with ThreadPoolExecutor(max_workers=a.workers) as ex:
        futs = {ex.submit(process, s, overrides, synced): s for s in todo}
        for f in as_completed(futs):
            s = futs[f]
            try:
                rec, plan, missing = f.result()
            except Exception as e:  # noqa: BLE001
                rec, plan, missing = {"title": s.get("title"), "status": "error", "error": repr(e)[:300], "at": now()}, None, None
                log.warning("error %s: %r", s.get("title"), e)
            with lock:
                old_plan = (progress["series"].get(s["id"]) or {}).get("plan")
                progress["series"][s["id"]] = rec
                if plan and plan["entries"]:
                    save_json(os.path.join(ROOT, rec["plan"]), plan)
                elif old_plan and os.path.exists(os.path.join(ROOT, old_plan)):
                    os.remove(os.path.join(ROOT, old_plan))
                if rec.get("tmdb_tv"):
                    k = str(rec["tmdb_tv"])
                    if missing:
                        prev = missing_all["shows"].get(k)
                        if prev and prev.get("cr_series_id") != s["id"]:
                            missing.setdefault("other_cr_series", prev.get("other_cr_series", []))
                            missing["other_cr_series"].append(prev.get("cr_series_id"))
                        missing_all["shows"][k] = missing
                    else:
                        missing_all["shows"].pop(k, None)
                done += 1
                if done % 25 == 0:
                    flush()
                    log.info("progress %d/%d", done, len(todo))
    flush()
    write_index(progress, series)


def write_index(progress, series):
    rows, unmatched = [], {}
    by_id = {s["id"]: s for s in series}
    for sid, rec in progress["series"].items():
        if sid not in by_id:
            continue
        if rec.get("status") == "unmatched":
            s = by_id[sid]
            unmatched[sid] = {"title": rec.get("title"), "slug": rec.get("slug"),
                              "cr_url": "https://www.crunchyroll.com/ar/series/%s/%s" % (sid, rec.get("slug") or ""),
                              "launch_year": s.get("series_launch_year"), "cr_arabic_episodes": rec.get("cr_arabic_episodes"),
                              "reason": (rec.get("match") or {}).get("reason"),
                              "tmdb_candidates": (rec.get("match") or {}).get("candidates")}
        if rec.get("plan") and rec.get("to_fill"):
            p = load_json(os.path.join(ROOT, rec["plan"]), {})
            rows.append({"plan": rec["plan"], "cr_series_id": sid, "title": rec.get("title"),
                         "tmdb_tv": rec.get("tmdb_tv"), "tmdb_name": rec.get("tmdb_name"),
                         "tmdb_popularity": p.get("tmdb_popularity") or 0, "to_fill": rec["to_fill"],
                         "needs_review": (rec.get("stats") or {}).get("needs_review", 0)})
    rows.sort(key=lambda r: (-(r["tmdb_popularity"] or 0), -r["to_fill"]))
    save_json(INDEX, {"generated_at": now(), "lang": LANG, "order": "TMDB popularity (most popular first)",
                      "plans": len(rows), "episodes_to_fill": sum(r["to_fill"] for r in rows), "shows": rows})
    save_json(UNMATCHED, {"updated_at": now(), "count": len(unmatched),
                          "note": "No confident TMDB match: add 'CR_SERIES_ID': TMDB_TV_ID to data/show_overrides.json and rebuild",
                          "shows": unmatched})
    log.info("index: %d plans, %d episodes; unmatched shows: %d", len(rows), sum(r["to_fill"] for r in rows), len(unmatched))


if __name__ == "__main__":
    main()
