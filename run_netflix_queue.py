#!/usr/bin/env python3
"""Fill every verified Netflix plan listed in plans/netflix_index.json (most popular first).

  python run_netflix_queue.py [--min-delay 3 --max-delay 3] [--max-minutes 300] [--max-episodes 0] [--commit-every 50] [--dry-run]

Runs fully separate from the Crunchyroll queue so both can run at the same time:
  * reads plans/netflix/*.json, writes ONLY state/netflix_synced.json + state/netflix_queue_status.json
    and docs/netflix_data.json, and commits/pushes ONLY those files (core.gitsync paths=...);
  * Crunchyroll priority is re-checked at start: any TMDB show with a Crunchyroll plan, and any episode
    key in state/synced.json, is skipped (never written by Netflix);
  * only the Arabic episode title/overview are written; the live TMDB edit page is re-read before
    saving so existing Arabic text is never overwritten ("الحلقة N"/"حلقة N" count as empty and are
    never written as a title).
"""
import argparse
import logging
import os
import time

from _common import ROOT, setup_logging
from core import gitsync
from core.engine import FINAL, Editor, Stop, login_from_env, now, open_browser
from core.state import load_json, save_json

log = logging.getLogger("sync")
INDEX = os.path.join(ROOT, "plans", "netflix_index.json")
SYNCED = os.path.join(ROOT, "state", "netflix_synced.json")
STATUS = os.path.join(ROOT, "state", "netflix_queue_status.json")
HARD_STOPS = ("login_failed", "login_lost", "rate_limited", "too_many_errors")
LANG = "ar-SA"


def load_synced():
    st = load_json(SYNCED, {"episodes": {}})
    st.setdefault("episodes", {})
    return st


def plan_items(plan, synced, cr_tvs, cr_keys):
    items = []
    if int(plan.get("tmdb_tv") or 0) in cr_tvs:
        return items
    for e in plan.get("entries") or []:
        key = "%s:%s:%s:%s" % (e["tmdb_tv"], e["season"], e["episode"], plan.get("lang", LANG))
        if key in cr_keys:
            continue
        rec = synced["episodes"].get(key) or {}
        if rec.get("status") in FINAL or rec.get("failures", 0) >= 3:
            continue
        fields = {k: v for k, v in (("name", e.get("ar_name")), ("overview", e.get("ar_overview"))) if v}
        if fields:
            items.append({"key": key, "tv": e["tmdb_tv"], "s": e["season"], "n": e["episode"], "fields": fields,
                          "canon": None, "src": "netflix %s" % (e.get("netflix_episode_id") or "")})
    return items


def pending(index, synced, cr_tvs, cr_keys):
    out = []
    for row in index.get("shows") or []:
        plan = load_json(os.path.join(ROOT, row["plan"]), None)
        if plan:
            items = plan_items(plan, synced, cr_tvs, cr_keys)
            if items:
                out.append((row, items))
    return out


def refresh_dashboard():
    try:
        import build_netflix_dashboard_data
        build_netflix_dashboard_data.main()
    except Exception as e:  # noqa: BLE001
        log.warning("netflix dashboard refresh failed (ignored): %s", e)


def commit(msg):
    gitsync.commit_state(msg, paths=gitsync.NETFLIX_PATHS)


def write_outputs(**kv):
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            for k, v in kv.items():
                f.write("%s=%s\n" % (k, v))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--min-delay", type=float, default=3)
    ap.add_argument("--max-delay", type=float, default=3)
    ap.add_argument("--max-minutes", type=float, default=300)
    ap.add_argument("--max-episodes", type=int, default=0, help="stop after this many attempts (0 = no limit)")
    ap.add_argument("--commit-every", type=int, default=50)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    setup_logging()
    from build_netflix_plans import crunchyroll_coverage
    cr_tvs, cr_keys = crunchyroll_coverage()
    synced = load_synced()
    index = load_json(INDEX, {"shows": []})
    work = pending(index, synced, cr_tvs, cr_keys)
    total = sum(len(i) for _, i in work)
    status = {"started_at": now(), "run_id": os.environ.get("GITHUB_RUN_ID", "local"), "state": "starting",
              "shows_pending": len(work), "episodes_pending_at_start": total, "filled": 0, "failed": 0, "remaining": total}
    save_json(STATUS, status)
    log.info("netflix queue: %d shows / %d episodes pending (Crunchyroll reserves %d shows / %d keys)",
             len(work), total, len(cr_tvs), len(cr_keys))
    if a.dry_run or not total:
        for row, items in work[:15]:
            log.info("  %s (tv %s): %d episodes, first S%sE%s %s", row["title"], row["tmdb_tv"], len(items),
                     items[0]["s"], items[0]["n"], sorted(items[0]["fields"]))
        status.update(state="dry_run" if a.dry_run else "queue_empty", finished_at=now())
        save_json(STATUS, status)
        write_outputs(remaining=total, stop=status["state"], filled=0)
        return
    from playwright.sync_api import sync_playwright
    deadline = time.time() + a.max_minutes * 60
    stop, ed = None, None

    def on_save(p, rec):
        status.update(state="running", filled=ed.filled, failed=ed.failed, remaining=max(total - ed.attempted, 0),
                      last={"episode": "%s S%sE%s" % (p["tv"], p["s"], p["n"]), "result": rec.get("status"), "at": now()})
        save_json(STATUS, status)
        if ed.attempted % a.commit_every == 0:
            refresh_dashboard()
            commit("netflix: queue %d saved, %d remaining" % (ed.filled, status["remaining"]))

    with sync_playwright() as pw:
        browser, ctx = open_browser(pw)
        try:
            login_from_env(ctx)
        except Exception as e:  # noqa: BLE001
            log.error("TMDB login failed: %s", e)
            stop = "login_failed"
        if not stop:
            log.info("TMDB login OK")
            status["state"] = "logged_in"
            save_json(STATUS, status)
            ed = Editor(ctx, synced, min_delay=a.min_delay, max_delay=a.max_delay, deadline=deadline,
                        max_episodes=a.max_episodes,
                        on_save=on_save, synced_path=SYNCED)
            try:
                for row, items in work:
                    status["current_show"] = {"title": row["title"], "title_ar": row.get("title_ar"),
                                              "tmdb_tv": row["tmdb_tv"], "plan": row["plan"]}
                    log.info("== %s (tv %s): %d episodes", row["title"], row["tmdb_tv"], len(items))
                    ed.run(row["tmdb_tv"], items)
            except Stop as s:
                stop = s.reason
        browser.close()
    remaining = sum(len(i) for _, i in pending(index, synced, cr_tvs, cr_keys))
    status.update(state="stopped_" + stop if stop else "finished", stop_reason=stop or "",
                  filled=ed.filled if ed else 0, failed=ed.failed if ed else 0, remaining=remaining, finished_at=now())
    save_json(STATUS, status)
    refresh_dashboard()
    commit("netflix: queue run end (%s), %d remaining" % (status["state"], remaining))
    write_outputs(remaining=remaining, stop=stop or "finished", filled=status["filled"])
    log.info("END %s filled=%d failed=%d remaining=%d", status["state"], status["filled"], status["failed"], remaining)
    if stop in HARD_STOPS:
        raise SystemExit(3)


if __name__ == "__main__":
    main()
