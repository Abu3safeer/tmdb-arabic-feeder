#!/usr/bin/env python3
"""Build docs/netflix_data.json for the Netflix page of the dashboard (docs/netflix.html).

  python build_netflix_dashboard_data.py

Reads only Netflix files (plans/netflix_index.json, plans/netflix/*.json, state/netflix_*.json), so it
never touches the Crunchyroll dashboard data (docs/data.json).
"""
import json
import os
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.abspath(__file__))
RIYADH = timezone(timedelta(hours=3))
EDIT = "https://www.themoviedb.org/tv/%s/edit?active_nav_item=primary_facts&language=ar-SA"
NF = "https://www.netflix.com/sa/title/%s"
DEFAULT_SECONDS_PER_EP = 8.4


def _load(rel, default=None):
    try:
        with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def _parse(ts):
    try:
        return datetime.fromisoformat(ts)
    except (TypeError, ValueError):
        return None


def build():
    now = datetime.now(RIYADH)
    index = _load("plans/netflix_index.json", {"shows": []}) or {"shows": []}
    synced = (_load("state/netflix_synced.json", {}) or {}).get("episodes", {})
    status = _load("state/netflix_queue_status.json", {}) or {}
    missing = (_load("state/netflix_missing_show_titles.json", {}) or {}).get("shows", {})
    unmatched = (_load("state/netflix_unmatched.json", {}) or {}).get("shows", {})
    summ = _load("state/netflix_plan_build.json", {}) or {}
    cat = _load("state/netflix_catalog.json", {}) or {}
    done_keys = {k for k, v in synced.items() if v.get("status") in ("complete", "filled")}
    failed_keys = {k for k, v in synced.items() if v.get("status") == "failed" and v.get("failures", 0) >= 3}
    cur = (status.get("current_show") or {}).get("tmdb_tv")
    shows, tot, tot_done = [], 0, 0
    for row in index.get("shows") or []:
        p = _load(row["plan"]) or {}
        tv = row["tmdb_tv"]
        keys = ["%s:%s:%s:ar-SA" % (tv, e["season"], e["episode"]) for e in p.get("entries") or []]
        total, done = len(keys), sum(1 for k in keys if k in done_keys)
        stt = "done" if total and done >= total else ("in_progress" if done or (cur == tv and status.get("state") == "running") else "pending")
        shows.append({"name": row.get("tmdb_name") or row.get("title"), "en_title": row.get("title"), "ar_title": row.get("title_ar", ""),
                      "tmdb_tv": tv, "netflix_id": row.get("netflix_id"), "genres": row.get("genres") or [],
                      "total_to_fill": total, "done": done, "remaining": total - done,
                      "failed": sum(1 for k in keys if k in failed_keys), "status": stt, "method": row.get("method"),
                      "tmdb_url": "https://www.themoviedb.org/tv/%s" % tv, "tmdb_edit_url": EDIT % tv,
                      "nf_url": NF % row.get("netflix_id")})
        tot += total
        tot_done += done
    missing_titles = [{"en_title": m.get("english_title"), "nf_ar_title": m.get("netflix_title_ar", ""), "missing": m.get("missing", []),
                       "tmdb_tv": m.get("tmdb_id", tv), "tmdb_url": m.get("tmdb_url"), "tmdb_edit_url": m.get("tmdb_edit_url"),
                       "nf_url": m.get("netflix_url"), "popularity": m.get("tmdb_popularity", 0)}
                      for tv, m in missing.items()]
    missing_titles.sort(key=lambda x: -(x["popularity"] or 0))
    unm = [{"en_title": u.get("name_en"), "netflix_id": sid, "episodes": u.get("episodes"),
            "nf_url": NF % sid, "reason": u.get("error") or "; ".join("%s(%s): %s" % (t.get("tmdb_tv"), t.get("how"), t.get("why")) for t in u.get("tried") or []) or "لا يوجد مرشح في TMDB",
            "tmdb_search_url": "https://www.themoviedb.org/search/tv?query=%s" % (u.get("name_en") or "").replace(" ", "+")}
           for sid, u in unmatched.items()]
    unm.sort(key=lambda x: x["en_title"] or "")
    remaining = tot - tot_done
    t0, t1 = _parse(status.get("started_at")), _parse((status.get("last") or {}).get("at"))
    sec = DEFAULT_SECONDS_PER_EP
    if t0 and t1 and status.get("filled", 0) >= 20 and t1 > t0:
        sec = max((t1 - t0).total_seconds() / status["filled"], 3)
    sc = summ.get("status_counts") or {}
    st_state = status.get("state", "not_started")
    summary = {
        "catalog_shows": cat.get("count", summ.get("catalog_shows", 0)), "catalog_episodes": cat.get("episodes_total", 0),
        "shows_matched": sc.get("matched", 0) + sc.get("crunchyroll_priority", 0),
        "shows_crunchyroll_priority": sc.get("crunchyroll_priority", 0), "shows_unmatched": sc.get("unmatched", 0) + sc.get("error", 0),
        "shows_no_arabic": sc.get("no_arabic", 0) + sc.get("no_episodes", 0),
        "shows_queued": len(shows), "shows_done": sum(1 for s in shows if s["status"] == "done"),
        "shows_in_progress": sum(1 for s in shows if s["status"] == "in_progress"),
        "episodes_total": tot, "episodes_filled": tot_done, "episodes_remaining": remaining,
        "episodes_already_on_tmdb": summ.get("episodes_already_on_tmdb", 0),
        "crunchyroll_priority_keys": summ.get("crunchyroll_priority_episode_keys_skipped", 0),
        "missing_titles": len(missing_titles),
        "percent": round(100.0 * tot_done / tot, 2) if tot else 0.0,
        "seconds_per_episode": round(sec, 1), "eta_hours": round(remaining * sec / 3600, 1),
        "queue": {"state": st_state, "running": st_state in ("running", "logged_in", "starting"),
                  "finished": st_state in ("finished", "queue_empty"), "run_id": status.get("run_id"),
                  "started_at": status.get("started_at"), "run_filled": status.get("filled", 0),
                  "run_failed": status.get("failed", 0), "last": status.get("last"),
                  "current_show": (status.get("current_show") or {}).get("title"), "stop_reason": status.get("stop_reason", "")},
    }
    return {"generated_at": now.isoformat(timespec="seconds"), "summary": summary, "shows": shows,
            "missing_titles": missing_titles, "unmatched_shows": unm,
            "crunchyroll_priority": summ.get("crunchyroll_priority_list", [])}


def main():
    data = build()
    out = os.path.join(ROOT, "docs", "netflix_data.json")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    tmp = out + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, out)
    s = data["summary"]
    print("docs/netflix_data.json: %d shows, %d/%d episodes (%.2f%%), %d missing titles, %d unmatched" % (
        len(data["shows"]), s["episodes_filled"], s["episodes_total"], s["percent"], len(data["missing_titles"]), len(data["unmatched_shows"])))


if __name__ == "__main__":
    main()
