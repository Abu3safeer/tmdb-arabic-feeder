#!/usr/bin/env python3
"""Build docs/data.json for the GitHub Pages dashboard (fast: reads existing JSON only).

  python build_dashboard_data.py
"""
import glob
import json
import os
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.abspath(__file__))
RIYADH = timezone(timedelta(hours=3))
EDIT = "https://www.themoviedb.org/tv/%s/edit?active_nav_item=primary_facts&language=ar-SA"
DEFAULT_SECONDS_PER_EP = 8.4


def _load(rel, default=None):
    try:
        with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def _cr_url(cid, slug):
    return "https://www.crunchyroll.com/ar/series/%s/%s" % (cid, slug) if cid else ""


def _parse(ts):
    try:
        return datetime.fromisoformat(ts)
    except (TypeError, ValueError):
        return None


def build():
    now = datetime.now(RIYADH)
    index = _load("plans/crunchyroll_index.json", {"shows": []})
    synced = (_load("state/synced.json", {}) or {}).get("episodes", {})
    status = _load("state/queue_status.json", {}) or {}
    missing = (_load("state/missing_show_titles.json", {}) or {}).get("shows", {})
    unmatched = (_load("state/unmatched_shows.json", {}) or {}).get("shows", {})
    catalog = {s["id"]: s for s in (_load("data/cr_series_catalog.json", {}) or {}).get("series", [])}
    done_keys = {k for k, v in synced.items() if v.get("status") in ("complete", "filled")}

    shows, needs_review_shows = [], []
    tot = {"entries": 0, "done": 0, "review": 0, "specials": 0, "already": 0}
    plan_files = [("plans/black_clover.json", None)] + [(r["plan"], r) for r in index.get("shows", [])]
    for rel, row in plan_files:
        p = _load(rel)
        if not p:
            continue
        st = p.get("stats") or {}
        entries = p.get("entries") or []
        tv = p.get("tmdb_tv")
        done = sum(1 for e in entries if "%s:%s:%s:ar-SA" % (tv, e.get("season"), e.get("episode")) in done_keys)
        total = len(entries)
        review = st.get("needs_review", len(p.get("needs_review") or []))
        specials = st.get("specials_skipped", len(p.get("specials_skipped") or []))
        already = p.get("already_done", st.get("already_done", 0)) or 0
        cid, slug = p.get("series_id"), p.get("series_slug") or ""
        if not slug and cid in catalog:
            slug = catalog[cid].get("slug", "")
        cur = (status.get("current_show") or {}).get("tmdb_tv")
        stt = "done" if total and done >= total else ("in_progress" if done > 0 or (cur == tv and status.get("state") == "running") else "pending")
        item = {
            "name": p.get("tmdb_name") or p.get("series_title"), "en_title": p.get("series_title") or p.get("tmdb_name"),
            "tmdb_tv": tv, "cr_series_id": cid, "cr_slug": slug, "total_to_fill": total, "done": done,
            "remaining": total - done, "needs_review": review, "already_done": already, "status": stt,
            "tmdb_url": "https://www.themoviedb.org/tv/%s" % tv, "tmdb_edit_url": EDIT % tv, "cr_url": _cr_url(cid, slug),
        }
        shows.append(item)
        tot["entries"] += total; tot["done"] += done; tot["review"] += review
        tot["specials"] += specials; tot["already"] += already
        if review > 0:
            needs_review_shows.append({"name": item["name"], "count": review, "tmdb_tv": tv, "tmdb_url": item["tmdb_url"],
                                       "tmdb_edit_url": item["tmdb_edit_url"], "cr_url": item["cr_url"]})
    needs_review_shows.sort(key=lambda x: -x["count"])

    missing_titles = []
    for tv, m in missing.items():
        cid = m.get("cr_series_id")
        c = catalog.get(cid, {})
        missing_titles.append({
            "en_title": m.get("en_title"), "ar_title_current": m.get("ar_title_current", ""),
            "cr_ar_title": m.get("cr_ar_title") or (c.get("title") if c.get("title_is_arabic") else ""),
            "cr_ar_desc": m.get("cr_ar_desc", ""), "cr_has_ar_desc": bool(c.get("description_is_arabic")),
            "cr_episodes": c.get("episode_count"), "year": c.get("series_launch_year"),
            "tmdb_tv": m.get("tmdb_tv", tv), "tmdb_url": "https://www.themoviedb.org/tv/%s" % tv,
            "tmdb_edit_url": EDIT % tv, "cr_series_id": cid,
            "cr_url": m.get("cr_url") or _cr_url(cid, m.get("cr_slug", "")),
        })

    unm = []
    for cid, u in unmatched.items():
        q = (u.get("title") or "").replace(" ", "+")
        unm.append({"en_title": u.get("title"), "cr_ar_title": u.get("cr_ar_title", ""), "year": u.get("launch_year"),
                    "episodes": u.get("cr_arabic_episodes"), "cr_series_id": cid, "cr_slug": u.get("slug"),
                    "cr_url": u.get("cr_url") or _cr_url(cid, u.get("slug", "")),
                    "tmdb_search_url": "https://www.themoviedb.org/search/tv?query=%s" % q,
                    "reason": u.get("reason", "")})

    # queue status / speed / ETA
    q_total = sum(s["total_to_fill"] for s in shows if s["tmdb_tv"] != 73223)
    q_done = sum(s["done"] for s in shows if s["tmdb_tv"] != 73223)
    remaining = q_total - q_done
    t0, t1 = _parse(status.get("started_at")), _parse((status.get("last") or {}).get("at"))
    sec = DEFAULT_SECONDS_PER_EP
    if t0 and t1 and status.get("filled", 0) >= 20 and t1 > t0:
        sec = max((t1 - t0).total_seconds() / status["filled"], 3)
    scanned = len(((_load("state/plan_build_progress.json", {}) or {}).get("series")) or {}) or (len(index.get("shows", [])) + len(unm))
    st_state = status.get("state", "unknown")
    summary = {
        "shows_scanned": scanned, "shows_matched": max(scanned - len(unm), 0),
        "shows_queued": len(shows), "shows_done": sum(1 for s in shows if s["status"] == "done"),
        "shows_in_progress": sum(1 for s in shows if s["status"] == "in_progress"),
        "shows_pending": sum(1 for s in shows if s["status"] == "pending"),
        "shows_unmatched": len(unm), "missing_titles": len(missing_titles),
        "episodes_total": q_total, "episodes_filled": q_done, "episodes_remaining": remaining,
        "episodes_already_filled_before": tot["already"], "episodes_needs_review": tot["review"],
        "specials_skipped": tot["specials"],
        "percent": round(100.0 * q_done / q_total, 2) if q_total else 100.0,
        "seconds_per_episode": round(sec, 1), "eta_hours": round(remaining * sec / 3600, 1),
        "queue": {"state": st_state, "running": st_state in ("running", "logged_in", "starting"),
                  "finished": st_state in ("finished", "queue_empty"), "run_id": status.get("run_id"),
                  "started_at": status.get("started_at"), "run_filled": status.get("filled", 0),
                  "run_failed": status.get("failed", 0), "last": status.get("last"),
                  "current_show": (status.get("current_show") or {}).get("title"), "stop_reason": status.get("stop_reason", "")},
    }
    return {"generated_at": now.isoformat(timespec="seconds"), "summary": summary, "shows": shows,
            "missing_titles": missing_titles, "unmatched_shows": unm, "needs_review_shows": needs_review_shows}


def main():
    data = build()
    out = os.path.join(ROOT, "docs", "data.json")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
    s = data["summary"]
    print("docs/data.json: %d shows, %d/%d episodes (%.2f%%), %d missing titles, %d unmatched" % (
        len(data["shows"]), s["episodes_filled"], s["episodes_total"], s["percent"], len(data["missing_titles"]), len(data["unmatched_shows"])))


if __name__ == "__main__":
    main()
