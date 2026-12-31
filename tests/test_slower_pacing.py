import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
import types
import unittest
from contextlib import contextmanager
from unittest import mock


import run_all_languages as ral
from core import mlstate as st, tmdb_web
from core.engine import BrowserSession, Stop

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class SlowerPacing(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = self.tmp.name
        self.state = os.path.join(self.d, "s")
        os.makedirs(self.state)
        self.addCleanup(self.tmp.cleanup)
        for p in (mock.patch.object(tmdb_web, "POST_SUBMIT_WAIT", 2.5),
                  mock.patch.object(tmdb_web, "rate_limit_observer", None),
                  mock.patch.object(ral, "ROOT", self.d),
                  mock.patch.dict(os.environ, {"GITHUB_OUTPUT": os.path.join(self.d, "out")})):
            p.start()
            self.addCleanup(p.stop)

    def text(self):
        with open(os.path.join(ROOT, ".github/workflows/all_languages.yml"), encoding="utf-8") as f:
            return f.read()

    def test_workflow_and_defaults(self):
        text = self.text()
        self.assertIn('minutes: { description: "Minutes of work per run", default: "325" }', text)
        self.assertIn('workers: { description: "Parallel workers (at most 19; the free plan allows 20 jobs)", default: "19" }', text)
        self.assertIn("max-parallel: 19", text)
        self.assertIn("cancel-in-progress: false", text)
        self.assertIn("timeout-minutes: 355", text)
        # the delays now come from the pacing profile chosen by the plan job; without one they stay 3 / 2.5
        self.assertIn("needs.plan.outputs.min_delay || '3'", text)
        self.assertIn("needs.plan.outputs.post_submit_wait || '2.5'", text)
        captured = []
        with mock.patch.object(sys, "argv", ["run_all_languages.py", "work", "--queue", "q"]),              mock.patch.object(ral, "cmd_work", side_effect=captured.append),              mock.patch.object(ral, "setup_logging"):
            ral.main()
        self.assertEqual((captured[0].min_delay, captured[0].post_submit_wait), (3, 2.5))

    def test_window_upgrades_old_runs_and_leaves_time_to_save(self):
        text = self.text()
        start = text.index('          if [ -z ') 
        end = text.index('          python run_all_languages.py work', start)
        import textwrap
        block = textwrap.dedent(text[start:end])
        for minutes, only, expected in [(55, "", 325), (165, "", 325), (325, "", 325), (10, "movie:1", 10)]:
            script = block.replace("$" + "{{ inputs.only }}", only) + 'echo "$MINUTES"'
            got = subprocess.check_output(["bash", "-e", "-c", script], env=dict(os.environ, MINUTES=str(minutes)), text=True)
            self.assertEqual(float(got), expected)
        self.assertEqual(ral.safe_work_minutes(325, started=1000, now=1000), 325)
        self.assertEqual(ral.safe_work_minutes(600, started=1000, now=1000), 325)
        self.assertEqual(ral.safe_work_minutes(325, started=1000, now=1000 + 30 * 60), 305)
        self.assertEqual(ral.safe_work_minutes(10, started=1000, now=1000), 10)

    def run_worker(self, limited=False, login=False):
        queue = os.path.join(self.d, "q.json")
        st.write_json(queue, {"shows": []})
        writes = []

        def put(path, text, message):
            writes.append(path)
            full = os.path.join(self.state, path)
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, "w") as f:
                f.write(text)
            return True

        remote = mock.Mock()
        remote.put.side_effect = put
        session = BrowserSession(None)
        response = mock.Mock(status=429, url="https://www.themoviedb.org/x", headers={"retry-after": "34200"})

        def login_fn(reason):
            if login:
                session.retry_after = 34200
                tmdb_web.observe_rate_limit(response)
                raise Stop("rate_limited")

        session.recycle = login_fn

        def run(w):
            w.saves["de-DE"] += 7
            self.assertEqual(w.editor.min_delay, 8)
            self.assertEqual(tmdb_web.POST_SUBMIT_WAIT, 5)
            if limited:
                w.editor._on_resp(response)
                w.editor._rate_backoff()
            return "deadline"

        @contextmanager
        def pw():
            yield None

        fake = types.ModuleType("playwright.sync_api")
        fake.sync_playwright = pw
        a = argparse.Namespace(queue=queue, worker="0", minutes=325, dry_run=False, max_saves=0,
                               languages="", min_delay=8, post_submit_wait=5)
        with mock.patch.dict(sys.modules, {"playwright.sync_api": fake}), \
             mock.patch.object(st, "Remote", return_value=remote), \
             mock.patch.object(ral, "BrowserSession", return_value=session), \
             mock.patch.object(ral, "start_watchdog"), \
             mock.patch.object(ral.Worker, "run", run):
            ral.cmd_work(a)
        return st.read_json(os.path.join(self.state, "metrics/0.json"), {}), writes

    def output(self):
        p = os.path.join(self.d, "out")
        with open(p) as f:
            text = f.read()
        os.remove(p)
        return text

    def test_stretch_combines_runs_and_preserves_daily_totals(self):
        st.write_json(os.path.join(self.state, "control.json"), {"daily": {"2026-12-28": 100}, "daily_counted": []})

        def add_record(n):
            os.makedirs(os.path.join(self.state, "w"), exist_ok=True)
            with open(os.path.join(self.state, "w/0.jsonl"), "w") as f:
                f.write(st.dump_lines([{"id": "a", "status": "partial", "checked_at": st.iso(st.utcnow()), "filled": n}]))

        m, _ = self.run_worker()
        self.assertEqual(m["saved"], 7)
        self.assertIsNone(m["saves_before_first_429"])
        add_record(7)
        ral.cmd_finish(mock.Mock(state=self.state))
        self.assertIn("again=true", self.output())  # window ended, no cooldown: continue immediately
        c = st.read_json(os.path.join(self.state, "control.json"), {})
        self.assertFalse(c["stretches"][0]["closed"])

        m, writes = self.run_worker(limited=True)
        self.assertEqual(m["saves_before_first_429"], 7)
        self.assertEqual(m["retry_after_seconds"], 34200)
        self.assertLess(writes.index("cool/0.json"), writes.index("metrics/0.json"))
        add_record(14)
        clock = st.utcnow()
        from datetime import timedelta
        with mock.patch.object(st, "utcnow", return_value=clock + timedelta(seconds=2)):
            ral.cmd_finish(mock.Mock(state=self.state))
        c = st.read_json(os.path.join(self.state, "control.json"), {})
        self.assertEqual(len(c["stretches"]), 1)
        s = c["stretches"][0]
        self.assertTrue(s["closed"])
        self.assertEqual(s["saved"], 14)
        self.assertEqual(len(s["runs"]), 2)
        self.assertEqual(s["workers"]["0"]["saves_before_first_429"], 14)
        self.assertEqual(s["retry_after_seconds"], 34200)
        self.assertGreaterEqual(s["duration_minutes"], 0)
        self.assertIn("saves_per_hour", s)
        self.assertEqual(sum(c["daily"].values()), 100 + 14)
        self.assertEqual(os.listdir(os.path.join(self.state, "metrics")), [])
        self.assertIn("again=true", self.output())

    def test_login_limit_is_recorded(self):
        m, _ = self.run_worker(login=True)
        self.assertEqual(m["saves_before_first_429"], 0)
        self.assertEqual(m["retry_after_seconds"], 34200)

    def test_bad_statistics_do_not_break_finish(self):
        st.write_json(os.path.join(self.state, "metrics/0.json"),
                      {"started_at": "bad", "ended_at": "bad", "worker": "0", "saved": 1})
        st.write_json(os.path.join(self.state, "control.json"), {"daily": {"2026-12-28": 100}, "daily_counted": []})
        ral.cmd_finish(mock.Mock(state=self.state))
        c = st.read_json(os.path.join(self.state, "control.json"), {})
        self.assertEqual(c["daily"]["2026-12-28"], 100)
        self.assertEqual(sum(c["daily"].values()), 100)
        self.assertNotIn("stretches", c)


if __name__ == "__main__":
    unittest.main()
