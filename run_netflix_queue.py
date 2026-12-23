#!/usr/bin/env python3
"""Fill every verified Netflix plan listed in plans/netflix_index.json (most popular first).

  python run_netflix_queue.py [--min-delay 3 --max-delay 3] [--max-minutes 60] [--max-episodes 0] [--commit-every 15] [--dry-run]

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
import threading

from _common import ROOT, setup_logging
from core import gitsync
from core.engine import FINAL, now
from core.queue_runner import HARD_STOPS, run_batches, write_outputs
from core.state import load_json, save_json

log = logging.getLogger("sync")
INDEX = os.path.join(ROOT, "plans", "netflix_index.json")
SYNCED = os.path.join(ROOT, "state", "netflix_synced.json")
STATUS = os.path.join(ROOT, "state", "netflix_queue_status.json")
LEGACY_PAUSE = os.path.join(ROOT, "state", "legacy_queue_paused.json")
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


COMMIT_PATHS = gitsync.NETFLIX_PATHS


def commit(msg):
    gitsync.commit_state(msg, paths=COMMIT_PATHS)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--min-delay", type=float, default=3)
    ap.add_argument("--max-delay", type=float, default=3)
    ap.add_argument("--max-minutes", type=float, default=60)
    ap.add_argument("--max-episodes", type=int, default=0, help="stop after this many attempts (0 = no limit)")
    ap.add_argument("--commit-every", type=int, default=15)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--shard", type=int, default=0, help="this worker's shard index (0..shards-1)")
    ap.add_argument("--shards", type=int, default=1, help="number of parallel workers for this platform (1 = classic single queue)")
    ap.add_argument("--part", type=int, default=0, help="part of the shard (state/netflix_split.json, core/split.py)")
    a = ap.parse_args()
    setup_logging()
    from core.queue_runner import write_outputs as _wo
    if a.shards <= 1 and os.path.exists(LEGACY_PAUSE) and not a.dry_run:
        # the classic single queue is paused while sharded workers run (prevents double writes)
        log.warning("classic Netflix queue is paused (%s exists) -> exiting without editing", LEGACY_PAUSE)
        _wo(remaining=0, stop="paused", filled=0, progress=0)
        return
    from core import shards as sh
    sharded = a.shards > 1
    if sharded and not 0 <= a.shard < a.shards:
        raise SystemExit("--shard must be in 0..%d" % (a.shards - 1))
    if sharded:
        ctrl = load_json(os.path.join(ROOT, "state", "shard_control.json"), None)
        if ctrl is not None and int((ctrl.get("active") or {}).get("netflix", 0)) != a.shards:
            # this shard layout is no longer the active one (level changed / stopped) -> exit, do not chain
            log.warning("shard layout %d is not active for netflix -> exiting without editing", a.shards)
            from core.queue_runner import write_outputs as _wo2
            _wo2(remaining=0, stop="inactive_layout", filled=0, progress=0)
            return
    from core import split
    from core.engine import Stop
    sp = split.NO_SPLIT
    if sharded and os.environ.get("COMMIT_STATE") == "1":
        sp = split.acquire(a.shard, a.shards, a.part)
        if sp is None:  # slice not free (or gone): never edit; chain only if it may become free
            exists = a.part < split.shard_split(split.remote_json(split.SPLIT_REL), a.shard, a.shards)["parts"]
            rel = sh.shard_status_rel("netflix", a.shard, a.shards, a.part)
            st = load_json(os.path.join(ROOT, rel), {}) or {}
            st.update(state="stopped_handoff_wait", stop_reason="handoff_wait", finished_at=now())
            save_json(os.path.join(ROOT, rel), st)
            gitsync.commit_state("netflix: shard %d/%d part %d handoff wait ended" % (a.shard, a.shards, a.part), paths=[rel])
            _wo(remaining=1 if exists else 0, stop="handoff_wait", filled=0, progress=1)
            return

    def mine(tv):
        return sh.owns(tv, a.shard, a.shards) and split.part_of(tv, sp) == a.part

    from build_netflix_plans import crunchyroll_coverage
    cr_tvs, cr_keys = crunchyroll_coverage()
    cr_keys = set(cr_keys) | set(sh.shard_episodes("crunchyroll"))  # Crunchyroll shards keep priority too
    writer = None
    synced = sh.load_merged("netflix")  # base + shard records, so episodes filled by shards are never redone
    if sharded:
        writer = sh.ShardWriter("netflix", a.shard, a.shards, a.part)
        writer.snapshot(synced)
    index = load_json(INDEX, {"shows": []})
    work = pending(index, synced, cr_tvs, cr_keys)
    if sharded:
        work = [(row, items) for row, items in work if mine(row["tmdb_tv"])]
    total = sum(len(i) for _, i in work)
    if sharded:
        global STATUS
        STATUS = os.path.join(ROOT, sh.shard_status_rel("netflix", a.shard, a.shards, a.part))
    status = {"started_at": now(), "shard": "%d/%d" % (a.shard, a.shards) if sharded else "single",
              "part": a.part, "split_gen": sp["gen"],
              "run_id": os.environ.get("GITHUB_RUN_ID", "local"), "state": "starting",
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

    label = "netflix: queue"
    if sharded:
        global COMMIT_PATHS
        COMMIT_PATHS = [sh.shard_synced_rel("netflix", a.shard, a.shards, a.part),
                        sh.shard_status_rel("netflix", a.shard, a.shards, a.part)]
        label = "netflix: queue shard %d/%d%s" % (a.shard, a.shards, " part %d" % a.part if a.part else "")

    def checkpoint(msg):
        if not sharded:
            refresh_dashboard()
        commit(msg)

    def batch_checkpoint(msg):
        checkpoint(msg)
        # (the hang watchdog also checkpoints, from its own thread: it must not be interrupted)
        if sharded and threading.current_thread() is threading.main_thread() and split.changed(a.shard, a.shards, sp["gen"]):
            raise Stop("split_changed")  # saved above; the chained run picks up the new split

    stop, ed = None, None
    try:
        stop, ed = run_batches(work, synced, total, status, STATUS, batch_checkpoint, a, label, state_writer=writer,
                               synced_path=SYNCED, max_episodes=a.max_episodes,
                               show_extra=lambda row: {"title_ar": row.get("title_ar")})
    finally:  # ALWAYS: final status + dashboard + commit/push, even on crash / cancel
        left = pending(index, synced, cr_tvs, cr_keys)
        if sharded:
            left = [(row, items) for row, items in left if mine(row["tmdb_tv"])]
        remaining = sum(len(i) for _, i in left)
        status.update(state="stopped_" + stop if stop else "finished", stop_reason=stop or "",
                      filled=ed.filled if ed else 0, failed=ed.failed if ed else 0,
                      remaining=remaining, finished_at=now())
        save_json(STATUS, status)
        checkpoint("netflix: queue batch end (%s), %d remaining" % (status["state"], remaining))
        write_outputs(remaining=remaining, stop=stop or "finished", filled=status["filled"],
                      progress=ed.attempted if ed else 0)
        log.info("END %s filled=%d failed=%d remaining=%d", status["state"], status["filled"], status["failed"], remaining)
    if stop in HARD_STOPS:
        raise SystemExit(3)


if __name__ == "__main__":
    main()
