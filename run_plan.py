#!/usr/bin/env python3
"""Execute verified plans STRICTLY: only plan["entries"] are written, to exactly the TMDB
season/episode the plan names. needs_review / unmatched are never touched.

  python run_plan.py plans/black_clover.json [more plans...] [--min-delay 3 --max-delay 3]
      [--max-episodes N] [--max-minutes 330] [--dry-run]

Per entry: skip if state/synced.json already has it; the live edit page is re-read before saving
(existing Arabic text is never overwritten, locked fields skipped); pause after every finished save;
clean stop on HTTP 429, lost login, 3 failures in a row or the time limit. state/ is committed
back to main every 20 saves and after each plan (COMMIT_STATE=1 on GitHub Actions).
"""
import argparse
import logging
import os
import time

from _common import ROOT, setup_logging
from core import gitsync
from core.engine import FINAL, Editor, Stop, load_synced, login_from_env, now, open_browser
from core.state import load_json, save_json

log = logging.getLogger("sync")
REQUIRED = ("tmdb_tv", "season", "episode", "cr_episode_id", "ar_name", "ar_overview", "match_method")


def plan_items(plan, synced):
    lang = plan.get("lang", "ar-SA")
    items = []
    for e in plan.get("entries") or []:
        miss = [k for k in REQUIRED if k not in e]
        if miss:
            raise SystemExit("plan entry missing %s: %s" % (miss, e))
        key = "%s:%s:%s:%s" % (e["tmdb_tv"], e["season"], e["episode"], lang)
        if (synced["episodes"].get(key) or {}).get("status") in FINAL:
            continue
        fields = {k: v for k, v in (("name", e.get("ar_name")), ("overview", e.get("ar_overview"))) if v}
        if fields:
            items.append({"key": key, "tv": e["tmdb_tv"], "s": e["season"], "n": e["episode"], "fields": fields,
                          "canon": e.get("canon"), "src": e.get("cr_label") or e.get("cr_episode_id")})
    return items


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("plans", nargs="+")
    ap.add_argument("--min-delay", type=float, default=3)
    ap.add_argument("--max-delay", type=float, default=3)
    ap.add_argument("--max-episodes", type=int, default=0)
    ap.add_argument("--max-minutes", type=float, default=330)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    setup_logging()
    synced = load_synced()
    work = []
    for p in a.plans:
        plan = load_json(p if os.path.isabs(p) else os.path.join(ROOT, p), None)
        if not plan:
            raise SystemExit("plan not found: %s" % p)
        items = plan_items(plan, synced)
        log.info("%s: %d to fill now (plan: %s; needs_review=%d unmatched=%d never touched)", p, len(items),
                 plan.get("stats"), len(plan.get("needs_review") or []), len(plan.get("unmatched") or []))
        work.append((p, plan, items))
    status_path = os.path.join(ROOT, "state", "last_run.json")
    status = {"started_at": now(), "plans": a.plans, "state": "starting", "filled": 0, "failed": 0,
              "total": sum(len(i) for _, _, i in work)}
    save_json(status_path, status)
    if a.dry_run or not status["total"]:
        status.update(state="dry_run" if a.dry_run else "nothing_to_do", finished_at=now())
        save_json(status_path, status)
        for _, _, items in work:
            for it in items[:400]:
                log.info("  would fill S%sE%s %s (src %s, canon=%s)", it["s"], it["n"], sorted(it["fields"]), it["src"], it["canon"])
        return
    from playwright.sync_api import sync_playwright
    deadline = time.time() + a.max_minutes * 60
    saves = {"n": 0}

    def on_save(p, rec):
        saves["n"] += 1
        status.update(state="running", filled=ed.filled, failed=ed.failed,
                      last={"episode": "S%sE%s" % (p["s"], p["n"]), "result": rec.get("status"), "at": now()})
        save_json(status_path, status)
        if saves["n"] % 20 == 0:
            gitsync.commit_state("state: %d episodes saved" % ed.filled)

    with sync_playwright() as pw:
        browser, ctx = open_browser(pw)
        try:
            login_from_env(ctx)
        except Exception as e:  # noqa: BLE001
            status.update(state="login_failed", error=str(e)[:300], finished_at=now())
            save_json(status_path, status)
            log.error("TMDB login failed: %s", e)
            raise SystemExit(2)
        log.info("TMDB login OK")
        status["state"] = "logged_in"
        save_json(status_path, status)
        ed = Editor(ctx, synced, min_delay=a.min_delay, max_delay=a.max_delay, deadline=deadline,
                    on_save=on_save, max_episodes=a.max_episodes)
        stop = None
        for p, plan, items in work:
            by_tv = {}
            for it in items:
                by_tv.setdefault(it["tv"], []).append(it)
            try:
                for tv, its in by_tv.items():
                    ed.run(tv, its)
            except Stop as s:
                stop = s.reason
            gitsync.commit_state("state: %s (%d saved)" % (os.path.basename(p), ed.filled))
            if stop:
                break
        browser.close()
    status.update(state="stopped_" + stop if stop else "finished", filled=ed.filled, failed=ed.failed, finished_at=now())
    save_json(status_path, status)
    log.info("END %s filled=%d failed=%d", status["state"], ed.filled, ed.failed)
    if stop in ("login_lost", "rate_limited", "too_many_errors"):
        raise SystemExit(3)


if __name__ == "__main__":
    main()
