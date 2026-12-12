#!/usr/bin/env python3
"""Fill every verified Crunchyroll plan listed in plans/crunchyroll_index.json, in index order.

  python run_queue.py [--index plans/crunchyroll_index.json] [--min-delay 3 --max-delay 3]
                      [--max-minutes 300] [--commit-every 50] [--dry-run]

Strict: only plan["entries"] are written, to exactly the TMDB season/episode named in the plan
(never touches Crunchyroll at runtime). Already-synced episodes (state/synced.json) and episodes that
failed 3 times are skipped. The live TMDB edit page is re-read before saving, so existing Arabic text
is never overwritten. Writes state/queue_status.json and, on GitHub Actions, the step outputs
remaining / stop / filled used by the self-chaining step.
"""
import argparse
import logging
import os
import time

from _common import ROOT, setup_logging
from core import gitsync
from core.engine import Editor, Stop, load_synced, login_from_env, now, open_browser
from core.state import load_json, save_json
from run_plan import plan_items

log = logging.getLogger("sync")
STATUS = os.path.join(ROOT, "state", "queue_status.json")
HARD_STOPS = ("login_failed", "login_lost", "rate_limited", "too_many_errors")


def pending(index, synced):
    out = []
    for row in index.get("shows") or []:
        plan = load_json(os.path.join(ROOT, row["plan"]), None)
        if not plan:
            continue
        items = [it for it in plan_items(plan, synced)
                 if (synced["episodes"].get(it["key"]) or {}).get("failures", 0) < 3]
        if items:
            out.append((row, items))
    return out


def refresh_dashboard():
    """Rebuild docs/data.json for the GitHub Pages dashboard; never allowed to break the queue."""
    try:
        import build_dashboard_data
        build_dashboard_data.main()
    except Exception as e:  # noqa: BLE001
        log.warning("dashboard refresh failed (ignored): %s", e)


def write_outputs(**kv):
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            for k, v in kv.items():
                f.write("%s=%s\n" % (k, v))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--index", default="plans/crunchyroll_index.json")
    ap.add_argument("--min-delay", type=float, default=3)
    ap.add_argument("--max-delay", type=float, default=3)
    ap.add_argument("--max-minutes", type=float, default=300)
    ap.add_argument("--commit-every", type=int, default=50)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    setup_logging()
    synced = load_synced()
    index = load_json(os.path.join(ROOT, a.index), {"shows": []})
    work = pending(index, synced)
    total = sum(len(i) for _, i in work)
    status = {"started_at": now(), "run_id": os.environ.get("GITHUB_RUN_ID", "local"), "state": "starting",
              "shows_pending": len(work), "episodes_pending_at_start": total, "filled": 0, "failed": 0,
              "remaining": total}
    save_json(STATUS, status)
    log.info("queue: %d shows / %d episodes pending", len(work), total)
    if a.dry_run or not total:
        for row, items in work[:15]:
            log.info("  %s (tv %s): %d episodes, first S%sE%s", row["title"], row["tmdb_tv"], len(items), items[0]["s"], items[0]["n"])
        status.update(state="dry_run" if a.dry_run else "queue_empty", finished_at=now())
        save_json(STATUS, status)
        write_outputs(remaining=total, stop=status["state"], filled=0)
        return
    from playwright.sync_api import sync_playwright
    deadline = time.time() + a.max_minutes * 60
    stop = None
    ed = None

    def on_save(p, rec):
        status.update(state="running", filled=ed.filled, failed=ed.failed, remaining=max(total - ed.attempted, 0),
                      last={"episode": "%s S%sE%s" % (p["tv"], p["s"], p["n"]), "result": rec.get("status"), "at": now()})
        save_json(STATUS, status)
        if ed.attempted % a.commit_every == 0:
            refresh_dashboard()
            gitsync.commit_state("state: queue %d saved, %d remaining" % (ed.filled, status["remaining"]))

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
            ed = Editor(ctx, synced, min_delay=a.min_delay, max_delay=a.max_delay, deadline=deadline, on_save=on_save)
            try:
                for row, items in work:
                    status["current_show"] = {"title": row["title"], "tmdb_tv": row["tmdb_tv"], "plan": row["plan"]}
                    log.info("== %s (tv %s): %d episodes", row["title"], row["tmdb_tv"], len(items))
                    ed.run(row["tmdb_tv"], items)
            except Stop as s:
                stop = s.reason
        browser.close()
    remaining = sum(len(i) for _, i in pending(index, synced))
    status.update(state="stopped_" + stop if stop else "finished", stop_reason=stop or "",
                  filled=ed.filled if ed else 0, failed=ed.failed if ed else 0,
                  remaining=remaining, finished_at=now())
    save_json(STATUS, status)
    refresh_dashboard()
    gitsync.commit_state("state: queue run end (%s), %d remaining" % (status["state"], remaining))
    write_outputs(remaining=remaining, stop=stop or "finished", filled=status["filled"])
    log.info("END %s filled=%d failed=%d remaining=%d", status["state"], status["filled"], status["failed"], remaining)
    if stop in HARD_STOPS:
        raise SystemExit(3)


if __name__ == "__main__":
    main()
