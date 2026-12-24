#!/usr/bin/env python3
"""Build verified TMDB episode plans from Netflix Arabic episode data -> plans/netflix/<slug>.json.

  python build_netflix_plans.py [--workers 10] [--limit N] [--only NETFLIX_ID ...]

For every show in state/netflix_catalog.json:
  1. read every season/episode from Netflix (no-login GraphQL) in ar-SA (title + synopsis) and en-US
     (English episode titles used to verify the match against TMDB);
  2. find the TMDB TV show (all genres): Wikidata Netflix->TMDB link first, else TMDB search on the
     English name; a candidate is accepted only when the episode structure and/or English episode
     titles confirm it (see verify());
  3. Crunchyroll priority: a TMDB show that has a Crunchyroll plan (plans/crunchyroll*, plans/*.json)
     is skipped entirely, and any TMDB episode key present in state/synced.json is never planned;
  4. live TMDB check (season endpoint, language=ar-SA): only fields that are really missing on TMDB
     are planned ("الحلقة N"/"حلقة N" placeholders count as missing, and are never written).
Outputs: plans/netflix/*.json, plans/netflix_index.json (most popular first), state/netflix_unmatched.json,
state/netflix_missing_show_titles.json, state/netflix_plan_build.json (summary).
"""
import argparse
import glob
import json
import logging
import os
import re
import threading
import unicodedata
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date
from difflib import SequenceMatcher

from _common import ROOT, setup_logging, tmdb_client
from core.engine import now
from core.state import load_json, save_json
from core.textclean import usable_overview, usable_title
from core.tmdb_api import fields_to_fill
from core.tmdb_web import is_placeholder
from sources.netflix import NetflixClient, NetflixSource

log = logging.getLogger("sync")
CATALOG = os.path.join(ROOT, "state", "netflix_catalog.json")
PLANS_DIR = os.path.join(ROOT, "plans", "netflix")
INDEX = os.path.join(ROOT, "plans", "netflix_index.json")
UNMATCHED = os.path.join(ROOT, "state", "netflix_unmatched.json")
MISSING = os.path.join(ROOT, "state", "netflix_missing_show_titles.json")
SUMMARY = os.path.join(ROOT, "state", "netflix_plan_build.json")
CACHE = os.path.join(ROOT, "work", "netflix", "cache")
LANG = "ar-SA"
GENERIC_EN = re.compile(r"^\s*(?:episode|ep\.?|chapter|part|capitulo|episodio|folge|épisode)\s*(?:\d+|[ivxlc]+|one|two|three|four|five|six|seven|eight|nine|ten)\s*$", re.I)


# ------------------------------------------------------------------ helpers
def norm(t):
    t = unicodedata.normalize("NFKD", (t or "")).lower()
    t = "".join(c for c in t if not unicodedata.combining(c))
    t = t.replace("&", " and ")
    t = re.sub(r"[^\w]+", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def name_sim(a, b):
    a, b = norm(a), norm(b)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    return SequenceMatcher(None, a, b).ratio()


def comparable(t):
    return bool(t) and not GENERIC_EN.match(t) and len(norm(t)) >= 3


def title_sim(a, b):
    raw_a, raw_b = a or "", b or ""
    a, b = norm(a), norm(b)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    # numbers must agree exactly ("January 21, 2025" is not "January 21, 2015"; "Homecoming 2025" is not "Homecoming")
    if re.findall(r"\d+", a) != re.findall(r"\d+", b):
        return 0.3
    # Netflix sometimes merges two segments ("Ghost Boy / La Larva de Amor") that TMDB lists separately
    if ("/" in raw_a) != ("/" in raw_b):
        return 0.3
    # tolerate "Chapter One: X" vs "X" / "X of Y" (small extra wording only)
    if len(a) >= 6 and len(b) >= 6 and (a in b or b in a) and abs(len(a) - len(b)) <= 25:
        return 0.9
    return SequenceMatcher(None, a, b).ratio()


def slugify(s):
    s = norm(s).replace(" ", "-")
    return s[:60].strip("-") or "show"


def crunchyroll_coverage():
    tvs, keys = set(), set()
    files = glob.glob(os.path.join(ROOT, "plans", "crunchyroll", "*.json")) + glob.glob(os.path.join(ROOT, "plans", "*.json"))
    for f in files:
        if os.path.basename(f) in ("netflix_index.json",):
            continue
        p = load_json(f, {}) or {}
        if p.get("source") == "netflix":
            continue
        if p.get("tmdb_tv"):
            tvs.add(int(p["tmdb_tv"]))
        for row in p.get("shows") or []:  # crunchyroll_index.json
            if row.get("tmdb_tv"):
                tvs.add(int(row["tmdb_tv"]))
        for e in p.get("entries") or []:
            keys.add("%s:%s:%s:%s" % (e.get("tmdb_tv"), e.get("season"), e.get("episode"), LANG))
    for k in (load_json(os.path.join(ROOT, "state", "synced.json"), {}) or {}).get("episodes", {}):
        keys.add(k)
        tvs.add(int(k.split(":")[0]))  # anything Crunchyroll already touched belongs to Crunchyroll
    ov = load_json(os.path.join(ROOT, "data", "show_overrides.json"), {}) or {}
    for v in (ov.get("shows") or ov).values() if isinstance(ov, dict) else []:
        tv = v.get("tmdb_tv") if isinstance(v, dict) else v
        if isinstance(tv, int) or (isinstance(tv, str) and tv.isdigit()):
            tvs.add(int(tv))
    return tvs, keys


_tl = threading.local()


def tmdb():
    if not hasattr(_tl, "t"):
        _tl.t = tmdb_client()
        _tl.t.pause = 0.2
    return _tl.t


def netflix_show(src, sid):
    path = os.path.join(CACHE, "%s.json" % sid)
    data = load_json(path, None)
    if data is None:
        data = src.show(sid) or {}
        save_json(path, data)
    return data or None


def tmdb_structure(tv_id):
    t = tmdb()
    tv = t.tv(tv_id)
    if not tv:
        return None, []
    eps = []
    for s in tv.get("seasons") or []:
        n = s.get("season_number") or 0
        if n > 0 and (s.get("episode_count") or 0) > 0:
            d = t.season(tv_id, n) or {}
            for e in d.get("episodes") or []:
                eps.append({"s": n, "n": e["episode_number"], "name": e.get("name") or "", "air_date": e.get("air_date") or ""})
    return tv, eps


# ------------------------------------------------------------------ episode mapping + verification
def flatten(nf):
    out = []
    for s in nf["seasons"]:
        for i, e in enumerate(s["episodes"], 1):
            out.append(dict(e, nf_season=s["season_number"], nf_episode=e.get("episode_number") or i))
    return out


def map_episodes(nf_eps, tm_eps, nf):
    """Try the three mappings; return (method, pairs[(nf_ep, tm_ep)], agree, disagree, comparable_n)."""
    tm_by = {(e["s"], e["n"]): e for e in tm_eps}
    tm_seasons = Counter(e["s"] for e in tm_eps)
    results = []

    def score(method, pairs):
        agree = dis = comp = 0
        for a, b in pairs:
            if comparable(a.get("title_en")) and comparable(b["name"]):
                comp += 1
                sim = title_sim(a["title_en"], b["name"])
                if sim >= 0.8:
                    agree += 1
                elif sim < 0.45:
                    dis += 1
        results.append((method, pairs, agree, dis, comp))

    # 1. same season number + episode number (per season, only when the season has that episode)
    pairs = []
    struct_equal = True
    for s in nf["seasons"]:
        if tm_seasons.get(s["season_number"]) != len(s["episodes"]):
            struct_equal = False
        for i, e in enumerate(s["episodes"], 1):
            te = tm_by.get((s["season_number"], e.get("episode_number") or i))
            if te:
                pairs.append((dict(e, nf_season=s["season_number"], nf_episode=e.get("episode_number") or i), te))
    if len(tm_seasons) != len(nf["seasons"]):
        struct_equal = False
    score("season_episode" + ("_exact" if struct_equal else ""), pairs)
    # 2. absolute order (Netflix often merges/splits seasons differently from TMDB)
    tm_sorted = sorted(tm_eps, key=lambda e: (e["s"], e["n"]))
    if nf_eps and len(nf_eps) == len(tm_sorted):
        score("absolute_exact", list(zip(nf_eps, tm_sorted)))
    # 3. unique English title matches
    pairs, used = [], set()
    for a in nf_eps:
        if not comparable(a.get("title_en")):
            continue
        best = [(title_sim(a["title_en"], b["name"]), b) for b in tm_eps if comparable(b["name"])]
        best = [x for x in best if x[0] >= 0.9]
        if len(best) == 1 and (best[0][1]["s"], best[0][1]["n"]) not in used:
            used.add((best[0][1]["s"], best[0][1]["n"]))
            pairs.append((a, best[0][1]))
    if pairs:
        score("english_title", pairs)
    return results


def choose_mapping(results, strong_show):
    """Pick the mapping we are sure about. Returns (method, accepted_pairs, verification) or None."""
    best = None
    for method, pairs, agree, dis, comp in results:
        if not pairs:
            continue
        ok = False
        if method == "english_title":
            ok = agree >= 3 or (strong_show and agree >= 1)
        elif comp >= 2:
            ok = agree / comp >= 0.6 and dis / comp <= 0.25
        elif method.endswith("_exact"):
            ok = strong_show and comp == agree  # structure identical; titles generic / not comparable
        if ok:
            key = (agree, method.endswith("_exact"), len(pairs))
            if not best or key > best[0]:
                best = (key, method, pairs, agree, dis, comp)
    if not best:
        return None
    _, method, pairs, agree, dis, comp = best
    accepted = []
    for a, b in pairs:
        if comparable(a.get("title_en")) and comparable(b["name"]) and title_sim(a["title_en"], b["name"]) < 0.45:
            continue  # this pair disagrees -> never written
        accepted.append((a, b))
    return method, accepted, {"agree": agree, "disagree": dis, "comparable": comp, "pairs": len(pairs)}


# ------------------------------------------------------------------ per show
def candidates(rec, nf):
    out = []
    for tv in rec.get("wikidata_tmdb_tv") or []:
        out.append((int(tv), "wikidata"))
    name = rec.get("name_en") or nf.get("title_en") or ""
    if name:
        seen = {c for c, _ in out}
        res = tmdb().search_tv(name)
        base = re.sub(r"\s*[:(].*$", "", name).strip()
        if not res and base and base != name:
            res = tmdb().search_tv(base)
        for r in res[:5]:
            if r["id"] not in seen and max(name_sim(name, r.get("name")), name_sim(name, r.get("original_name"))) >= 0.75:
                out.append((r["id"], "search"))
                seen.add(r["id"])
    return out[:4]


def resolve_show(rec, nf, nf_eps):
    """Find the TMDB show and the episode mapping we are sure about. Returns (result | None, tried)."""
    name = rec.get("name_en") or ""
    tried = []
    for tv_id, how in candidates(rec, nf):
        tv, tm_eps = tmdb_structure(tv_id)
        if not tv or not tm_eps:
            tried.append({"tmdb_tv": tv_id, "how": how, "why": "no TMDB episodes"})
            continue
        sim = max(name_sim(name, tv.get("name")), name_sim(name, tv.get("original_name")))
        nf_first = min((e.get("available_from") or "9999" for e in nf_eps), default="9999")[:4]
        tm_first = (tv.get("first_air_date") or "0000")[:4]
        year_ok = tm_first.isdigit() and nf_first.isdigit() and int(tm_first) <= int(nf_first) + 1
        strong = how == "wikidata" or (sim >= 0.95 and year_ok)
        pick = choose_mapping(map_episodes(nf_eps, tm_eps, nf), strong)
        if not pick:
            tried.append({"tmdb_tv": tv_id, "how": how, "name": tv.get("name"), "name_sim": round(sim, 2),
                          "why": "episodes not verified"})
            continue
        method, pairs, verification = pick
        if how == "search" and not verification["comparable"]:
            # only the episode structure confirms it (generic "Episode N" titles): the English name must
            # point to exactly one TMDB show, otherwise it is too ambiguous to write anything
            same = [r for r in tmdb().search_tv(name) if norm(name) in (norm(r.get("name")), norm(r.get("original_name")))]
            if len(same) != 1:
                tried.append({"tmdb_tv": tv_id, "how": how, "name": tv.get("name"), "name_sim": round(sim, 2),
                              "why": "ambiguous name (%d TMDB shows) and generic episode titles" % len(same)})
                continue
        return {"tv": tv, "tv_id": tv_id, "method": method, "pairs": pairs, "verification": verification,
                "how": how, "sim": sim}, tried
    return None, tried


def plan_one(src, rec, cr_tvs, cr_keys):
    sid = rec["show_id"]
    name = rec.get("name_en") or ""
    nf = netflix_show(src, sid)
    if not nf or not nf.get("seasons"):
        return {"status": "no_episodes", "show_id": sid, "name_en": name}
    nf_eps = flatten(nf)
    ar_ok = sum(1 for e in nf_eps if usable_title(e["title"]) or usable_overview(e["description"]))
    if not ar_ok:
        return {"status": "no_arabic", "show_id": sid, "name_en": name, "episodes": len(nf_eps)}
    found, tried = resolve_show(rec, nf, nf_eps)
    if found:
        if found["tv_id"] in cr_tvs:
            return {"status": "crunchyroll_priority", "show_id": sid, "name_en": name, "tmdb_tv": found["tv_id"],
                    "tmdb_name": found["tv"].get("name")}
        return build_plan(sid, name, nf, found["tv"], found["method"], found["pairs"], found["verification"],
                          found["how"], found["sim"], cr_keys)
    return {"status": "unmatched", "show_id": sid, "name_en": name, "episodes": len(nf_eps), "tried": tried,
            "netflix_url": "https://www.netflix.com/sa/title/%s" % sid}


def build_plan(sid, name, nf, tv, method, pairs, verification, how, sim, cr_keys):
    t = tmdb()
    tv_id = tv["id"]
    ar = {}
    for s in sorted({b["s"] for _, b in pairs}):
        for e in (t.get("/tv/%s/season/%s" % (tv_id, s), use_cache=False, language=LANG) or {}).get("episodes") or []:
            nm = (e.get("name") or "").strip()
            ar[(s, e["episode_number"])] = ("" if is_placeholder(nm) or not re.search(r"[\u0600-\u06FF]", nm) else nm,
                                             (e.get("overview") or "").strip())
    entries, already, cr_skip, no_text, seen = [], 0, 0, 0, set()
    for a, b in pairs:
        key = "%s:%s:%s:%s" % (tv_id, b["s"], b["n"], LANG)
        if key in seen:
            continue
        seen.add(key)
        if key in cr_keys:
            cr_skip += 1
            continue
        title = usable_title(a["title"])
        if is_placeholder(title):
            title = ""
        ov = usable_overview(a["description"])
        if not title and not ov:
            no_text += 1
            continue
        f = fields_to_fill(ar.get((b["s"], b["n"]), ("", "")), title, ov)
        if not f:
            already += 1
            continue
        entries.append({"tmdb_tv": tv_id, "season": b["s"], "episode": b["n"],
                        "netflix_episode_id": a.get("netflix_id"), "nf_season": a["nf_season"], "nf_episode": a["nf_episode"],
                        "nf_title_en": a.get("title_en", ""), "tmdb_name_en": b["name"], "tmdb_air_date": b["air_date"],
                        "ar_name": f.get("name", ""), "ar_overview": f.get("overview", ""),
                        "match_method": method, "fill": sorted(f)})
    entries.sort(key=lambda e: (e["season"], e["episode"]))
    # main show title / overview in Arabic
    tr = {}
    for x in (t.tv_translations(tv_id) or {}).get("translations") or []:
        if x.get("iso_639_1") == "ar" and x.get("iso_3166_1") == "SA":
            tr = x.get("data") or {}
    missing = [k for k in ("name", "overview") if not (tr.get(k) or "").strip()]
    plan = {"version": 1, "source": "netflix", "name": "%s-%s" % (slugify(name or tv.get("name")), sid),
            "netflix_id": sid, "netflix_title_en": name, "netflix_title_ar": nf.get("title", ""),
            "tmdb_tv": tv_id, "tmdb_name": tv.get("name"), "tmdb_popularity": tv.get("popularity") or 0,
            "tmdb_genres": [g.get("name") for g in tv.get("genres") or []], "lang": LANG, "built_at": now(),
            "show_match": {"how": how, "name_sim": round(sim, 2)}, "episode_match": dict(verification, method=method),
            "stats": {"to_fill": len(entries), "already_on_tmdb": already, "crunchyroll_priority": cr_skip,
                      "no_arabic_text": no_text, "netflix_episodes": sum(len(s["episodes"]) for s in nf["seasons"]),
                      "mapped": len(pairs)},
            "entries": entries}
    return {"status": "matched", "show_id": sid, "name_en": name, "plan": plan, "missing_title": missing}


# ------------------------------------------------------------------ main
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--workers", type=int, default=10)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--only", nargs="*")
    a = ap.parse_args()
    setup_logging()
    cat = load_json(CATALOG, None)
    if not cat:
        raise SystemExit("run build_netflix_catalog.py first")
    shows = list(cat["shows"].values())
    if a.only:
        shows = [s for s in shows if s["show_id"] in a.only]
    if a.limit:
        shows = shows[:a.limit]
    cr_tvs, cr_keys = crunchyroll_coverage()
    log.info("Crunchyroll priority: %d TMDB shows / %d episode keys reserved", len(cr_tvs), len(cr_keys))
    src = NetflixSource(client=NetflixClient())
    src.client.warm()
    os.makedirs(PLANS_DIR, exist_ok=True)
    results = []
    with ThreadPoolExecutor(a.workers) as ex:
        futs = {ex.submit(plan_one, src, s, cr_tvs, cr_keys): s for s in shows}
        for n, f in enumerate(as_completed(futs), 1):
            s = futs[f]
            try:
                r = f.result()
            except Exception as e:  # noqa: BLE001
                r = {"status": "error", "show_id": s["show_id"], "name_en": s.get("name_en"), "error": repr(e)[:300]}
            results.append(r)
            if n % 100 == 0:
                log.info("%d/%d shows: %s", n, len(shows), dict(Counter(x["status"] for x in results)))
    # resolve two Netflix ids -> same TMDB show: keep the one with more entries, others merged by key
    by_tv = {}
    for r in results:
        if r["status"] == "matched":
            by_tv.setdefault(r["plan"]["tmdb_tv"], []).append(r)
    if not a.only:
        for f in glob.glob(os.path.join(PLANS_DIR, "*.json")):
            os.remove(f)
    index, entries_total, already_total = [], 0, 0
    missing = load_json(MISSING, {"shows": {}}) if a.only else {"shows": {}}
    for tv_id, rs in by_tv.items():
        rs.sort(key=lambda r: len(r["plan"]["entries"]), reverse=True)
        main_r, keys = rs[0], {(e["season"], e["episode"]) for e in rs[0]["plan"]["entries"]}
        for other in rs[1:]:
            for e in other["plan"]["entries"]:
                if (e["season"], e["episode"]) not in keys:
                    keys.add((e["season"], e["episode"]))
                    main_r["plan"]["entries"].append(e)
            main_r["plan"].setdefault("also_netflix_ids", []).append(other["show_id"])
            other["status"] = "merged_into_%s" % main_r["show_id"]
        p = main_r["plan"]
        p["entries"].sort(key=lambda e: (e["season"], e["episode"]))
        p["stats"]["to_fill"] = len(p["entries"])
        already_total += sum(r["plan"]["stats"]["already_on_tmdb"] for r in rs)
        if main_r["missing_title"]:
            missing["shows"][str(tv_id)] = {
                "tmdb_id": tv_id, "tmdb_url": "https://www.themoviedb.org/tv/%s" % tv_id,
                "tmdb_edit_url": "https://www.themoviedb.org/tv/%s/edit?active_nav_item=translations" % tv_id,
                "english_title": p["tmdb_name"], "missing": main_r["missing_title"], "source": "netflix",
                "netflix_id": p["netflix_id"], "netflix_url": "https://www.netflix.com/sa/title/%s" % p["netflix_id"],
                "netflix_title_ar": p["netflix_title_ar"], "tmdb_popularity": p["tmdb_popularity"], "checked_at": now()}
        if not p["entries"]:
            continue
        rel = "plans/netflix/%s.json" % p["name"]
        save_json(os.path.join(ROOT, rel), p)
        entries_total += len(p["entries"])
        index.append({"plan": rel, "netflix_id": p["netflix_id"], "title": p["netflix_title_en"], "title_ar": p["netflix_title_ar"],
                      "tmdb_tv": tv_id, "tmdb_name": p["tmdb_name"], "tmdb_popularity": p["tmdb_popularity"],
                      "genres": p["tmdb_genres"], "to_fill": len(p["entries"]), "method": p["episode_match"]["method"]})
    index.sort(key=lambda r: r["tmdb_popularity"] or 0, reverse=True)
    counts = Counter(r["status"] if not r["status"].startswith("merged_into") else "merged_duplicate" for r in results)
    save_json(INDEX, {"generated_at": now(), "lang": LANG, "order": "TMDB popularity (most popular first)",
                      "plans": len(index), "episodes_to_fill": entries_total, "shows": index})
    unmatched = {r["show_id"]: {k: v for k, v in r.items() if k != "status"} for r in results if r["status"] in ("unmatched", "error")}
    save_json(UNMATCHED, {"updated_at": now(), "count": len(unmatched), "shows": unmatched})
    missing["count"] = len(missing["shows"])
    missing["updated_at"] = now()
    save_json(MISSING, missing)
    summary = {"generated_at": now(), "catalog_shows": len(shows), "status_counts": dict(counts),
               "plans": len(index), "episodes_to_fill": entries_total, "episodes_already_on_tmdb": already_total,
               "crunchyroll_priority_shows": counts.get("crunchyroll_priority", 0),
               "crunchyroll_priority_episode_keys_skipped": sum(r["plan"]["stats"]["crunchyroll_priority"] for r in results if r.get("plan")),
               "missing_show_titles": missing["count"],
               "crunchyroll_priority_list": [{"netflix_id": r["show_id"], "name": r["name_en"], "tmdb_tv": r["tmdb_tv"]}
                                             for r in results if r["status"] == "crunchyroll_priority"]}
    save_json(SUMMARY, summary)
    log.info("DONE %s", json.dumps({k: v for k, v in summary.items() if k != "crunchyroll_priority_list"}, ensure_ascii=False))


if __name__ == "__main__":
    main()
