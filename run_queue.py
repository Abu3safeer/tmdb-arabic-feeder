#!/usr/bin/env python3
"""Fill every verified Crunchyroll plan listed in plans/crunchyroll_index.json, in index order.

  python run_queue.py [--index plans/crunchyroll_index.json] [--min-delay 3 --max-delay 3]
                      [--max-minutes 60] [--commit-every 15] [--dry-run]

Strict: only plan["entries"] are written, to exactly the TMDB season/episode named in the plan
(never touches Crunchyroll at runtime). Already-synced episodes (state/synced.json) and episodes that
failed 3 times are skipped. The live TMDB edit page is re-read before saving, so existing Arabic text
is never overwritten. Writes state/queue_status.json and, on GitHub Actions, the step outputs
remaining / stop / filled used by the self-chaining step.
"""
import argparse
import logging
import os

from _common import ROOT, setup_logging
from core import gitsync
from core.engine import load_synced, now
from core.queue_runner import HARD_STOPS, run_batches, write_outputs
from core.state import load_json, save_json
from run_plan import plan_items

log = logging.getLogger("sync")
STATUS = os.path.join(ROOT, "state", "queue_status.json")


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


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--index", default="plans/crunchyroll_index.json")
    ap.add_argument("--min-delay", type=float, default=3)
    ap.add_argument("--max-delay", type=float, default=3)
    ap.add_argument("--max-minutes", type=float, default=60)
    ap.add_argument("--commit-every", type=int, default=15)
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

    def checkpoint(msg):
        refresh_dashboard()
        gitsync.commit_state(msg)

    stop, ed = None, None
    try:
        stop, ed = run_batches(work, synced, total, status, STATUS, checkpoint, a, "state: queue")
    finally:  # ALWAYS: final status + dashboard + commit/push, even on crash / cancel
        remaining = sum(len(i) for _, i in pending(index, synced))
        status.update(state="stopped_" + stop if stop else "finished", stop_reason=stop or "",
                      filled=ed.filled if ed else 0, failed=ed.failed if ed else 0,
                      remaining=remaining, finished_at=now())
        save_json(STATUS, status)
        checkpoint("state: queue batch end (%s), %d remaining" % (status["state"], remaining))
        write_outputs(remaining=remaining, stop=stop or "finished", filled=status["filled"],
                      progress=ed.attempted if ed else 0)
        log.info("END %s filled=%d failed=%d remaining=%d", status["state"], status["filled"], status["failed"], remaining)
    if stop in HARD_STOPS:
        raise SystemExit(3)


if __name__ == "__main__":
    main()
