#!/usr/bin/env python3
"""Build a VERIFIED fill plan (plans/<name>.json) by comparing Crunchyroll with TMDB.

  python build_plan.py --tmdb-tv 73223 --cr-series GRE50KV36 --name black_clover \
      --canon-map data/canon_maps/black_clover.json
  python build_plan.py --catalog --max-shows 20          # batch: match catalog shows to TMDB first

Writes plans/<name>.json with "entries" (verified, executed by run_plan.py), "needs_review" and
"unmatched" (never executed), and records shows whose main Arabic title/overview is missing in
state/missing_show_titles.json. Read-only against TMDB.
"""
import argparse
import logging
import os

from _common import ROOT, load_canon, setup_logging, tmdb_client
from core import matching
from core.engine import load_synced, save_synced
from core.planner import build_show_plan
from core.state import load_json, save_json
from sources.crunchyroll import CrunchyrollSource

log = logging.getLogger("sync")
PLANS = os.path.join(ROOT, "plans")
SHOW_MAP = os.path.join(ROOT, "state", "show_map.json")
OVERRIDES = os.path.join(ROOT, "data", "show_overrides.json")


def build_one(t, tmdb_tv, series_id, name, canon_map=None, slug="", lang="ar-SA"):
    src = CrunchyrollSource(lang, cache_dir=os.path.join(ROOT, "data", "cr_cache"))
    eps, origin = src.episodes(series_id)
    try:
        eps_en, _ = CrunchyrollSource("en-US", cache_dir=os.path.join(ROOT, "data", "cr_cache_en")).episodes(series_id)
    except Exception as e:  # noqa: BLE001
        log.warning("English Crunchyroll titles unavailable (%s): title check skipped", e)
        eps_en = []
    synced = load_synced()
    plan = build_show_plan(t, tmdb_tv, eps, eps_en, synced, lang, load_canon(canon_map), name=name,
                           series_id=series_id, series_slug=slug)
    plan["crunchyroll_origin"] = origin
    plan["canon_map"] = canon_map or ""
    save_synced(synced)
    path = os.path.join(PLANS, "%s.json" % name)
    save_json(path, plan)
    log.info("plan %s: %s", path, plan["stats"])
    return path, plan


def resolve_tmdb(t, series, show_map, overrides):
    sid = series["id"]
    if sid in overrides:
        return overrides[sid]
    if sid in show_map:
        return show_map[sid].get("tmdb_id")
    qs, year = matching.search_queries(series.get("title", ""), series.get("slug", ""))
    best = None
    for q in qs[:3]:
        ranked = matching.rank_candidates(t.search_tv(q), series.get("title", ""))
        ranked = [r for r in ranked if 16 in (r[2].get("genre_ids") or [])]
        if ranked and (best is None or ranked[0][0] > best[0]):
            best = ranked[0]
        if best and best[1] >= 0.95:
            break
    if best and best[1] >= 0.9:
        show_map[sid] = {"tmdb_id": best[2]["id"], "tmdb_name": best[2].get("name"), "sim": round(best[1], 3),
                         "title": series.get("title")}
        return best[2]["id"]
    show_map[sid] = {"tmdb_id": None, "title": series.get("title"),
                     "best": best and {"id": best[2]["id"], "name": best[2].get("name"), "sim": round(best[1], 3)}}
    return None


def catalog_series(max_shows, done_ids):
    cat = load_json(os.path.join(ROOT, "data", "cr_series_catalog.json"), {}).get("series") or []
    out = []
    for s in cat:
        if s["id"] in done_ids:
            continue
        if "ar-SA" in (s.get("subtitle_locales") or []) or s.get("description_is_arabic"):
            out.append(s)
        if max_shows and len(out) >= max_shows:
            break
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tmdb-tv", type=int)
    ap.add_argument("--cr-series")
    ap.add_argument("--name")
    ap.add_argument("--canon-map")
    ap.add_argument("--catalog", action="store_true")
    ap.add_argument("--max-shows", type=int, default=20)
    ap.add_argument("--lang", default="ar-SA")
    a = ap.parse_args()
    setup_logging()
    t = tmdb_client()
    if not a.catalog:
        if not (a.tmdb_tv and a.cr_series and a.name):
            raise SystemExit("--tmdb-tv, --cr-series and --name are required (or use --catalog)")
        build_one(t, a.tmdb_tv, a.cr_series, a.name, a.canon_map, lang=a.lang)
        return
    show_map = load_json(SHOW_MAP, {})
    overrides = load_json(OVERRIDES, {})
    progress = load_json(os.path.join(ROOT, "state", "catalog_progress.json"), {"planned": {}})
    for s in catalog_series(a.max_shows, set(progress["planned"])):
        tv = resolve_tmdb(t, s, show_map, overrides)
        save_json(SHOW_MAP, show_map)
        if not tv:
            log.info("no confident TMDB match for %s -> state/show_map.json (add data/show_overrides.json)", s["title"])
            progress["planned"][s["id"]] = {"status": "no_tmdb_match"}
        else:
            try:
                path, plan = build_one(t, tv, s["id"], "cr_" + s["slug"], slug=s["slug"], lang=a.lang)
                progress["planned"][s["id"]] = {"status": "planned", "plan": os.path.relpath(path, ROOT),
                                                "to_fill": plan["stats"]["to_fill"]}
            except Exception as e:  # noqa: BLE001
                log.warning("plan failed for %s: %r", s["title"], e)
                progress["planned"][s["id"]] = {"status": "error", "error": repr(e)[:200]}
        save_json(os.path.join(ROOT, "state", "catalog_progress.json"), progress)


if __name__ == "__main__":
    main()
