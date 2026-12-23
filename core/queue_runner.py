"""Shared resilient small-batch loop for run_queue.py (Crunchyroll) and run_netflix_queue.py (Netflix).

* state file written after EVERY episode (Editor), status file after every episode;
* git checkpoint (dashboard JSON + state) every --commit-every episodes (default 15, >= 30 s apart);
* final checkpoint ALWAYS runs: normal end, time limit, Stop, crash, SIGTERM/cancel, or a hang
  (watchdog: no episode finished for 15 min -> commit + exit, the workflow then chains the next batch).
"""
import logging
import os
import signal
import time

from .engine import BrowserSession, Editor, Stop, now, start_watchdog
from .state import save_json
from .tmdb_api import TMDB

log = logging.getLogger("sync")
HARD_STOPS = ("login_failed", "login_lost", "rate_limited", "too_many_errors")


def write_outputs(**kv):
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            for k, v in kv.items():
                f.write("%s=%s\n" % (k, v))


def api_client():
    key = os.environ.get("TMDB_API_KEY", "").strip()
    if not key:
        log.warning("TMDB_API_KEY not set -> no fast API pre-check")
        return None
    try:
        return TMDB(key, pause=0.05)
    except Exception as e:  # noqa: BLE001
        log.warning("TMDB API client unavailable (%s) -> no fast API pre-check", e)
        return None


def _sigterm(*_):
    raise KeyboardInterrupt("SIGTERM")


def run_batches(work, synced, total, status, status_path, checkpoint, a, label, synced_path=None,
                max_episodes=0, show_extra=None, state_writer=None):
    """Returns (stop_reason | None, editor | None). checkpoint(msg) = refresh dashboard + commit/push."""
    from playwright.sync_api import sync_playwright
    try:
        signal.signal(signal.SIGTERM, _sigterm)
    except ValueError:  # not in the main thread (tests)
        pass
    deadline = time.time() + a.max_minutes * 60
    holder = {"ed": None, "n": 0, "t": 0.0}
    stop = None

    def on_save(p, rec):
        ed = holder["ed"]
        status.update(state="running", filled=ed.filled, failed=ed.failed, attempted=ed.attempted,
                      skipped_already_on_tmdb=ed.skipped_api, remaining=max(total - ed.attempted, 0),
                      last={"episode": "%s S%sE%s" % (p["tv"], p["s"], p["n"]), "result": rec.get("status"), "at": now()})
        save_json(status_path, status)
        if ed.attempted - holder["n"] >= a.commit_every and time.time() - holder["t"] >= 30:
            holder.update(n=ed.attempted, t=time.time())
            checkpoint("%s: %d saved (%d done this batch), %d remaining" % (label, ed.filled, ed.attempted, status["remaining"]))

    def on_hang():
        ed = holder["ed"]
        status.update(state="stopped_hung", stop_reason="hung", finished_at=now())
        save_json(status_path, status)
        checkpoint("%s: batch end (watchdog: hung), %d saved" % (label, ed.filled if ed else 0))
        write_outputs(remaining=status.get("remaining", total), stop="hung", filled=ed.filled if ed else 0,
                      progress=ed.attempted if ed else 0)

    try:
        with sync_playwright() as pw:
            sess = BrowserSession(pw)
            try:
                try:
                    sess.start()
                except Exception as e:  # noqa: BLE001
                    log.error("TMDB login failed: %s", e)
                    stop = "login_failed"
                if not stop:
                    log.info("TMDB login OK")
                    status["state"] = "logged_in"
                    save_json(status_path, status)
                    ed = Editor(None, synced, min_delay=a.min_delay, max_delay=a.max_delay, deadline=deadline,
                                on_save=on_save, max_episodes=max_episodes, synced_path=synced_path,
                                session=sess, api=api_client(), state_writer=state_writer)
                    holder["ed"] = ed
                    start_watchdog(lambda: holder["ed"], on_hang)
                    for row, items in work:
                        cs = {"title": row["title"], "tmdb_tv": row["tmdb_tv"], "plan": row["plan"]}
                        cs.update(show_extra(row) if show_extra else {})
                        status["current_show"] = cs
                        log.info("== %s (tv %s): %d episodes", row["title"], row["tmdb_tv"], len(items))
                        ed.run(row["tmdb_tv"], items)
            except Stop as s:
                stop = s.reason
            finally:
                sess.close()
    except Stop as s:
        stop = s.reason
    except KeyboardInterrupt:
        log.warning("interrupted (cancel / SIGTERM) -> saving state")
        stop = "cancelled"
    except Exception:  # noqa: BLE001
        log.exception("unexpected crash -> saving state")
        stop = "crashed"
    return stop, holder["ed"]
