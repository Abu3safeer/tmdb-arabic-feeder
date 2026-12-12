"""Resilience: small-batch editor (re-login, backoff, permanent FieldsNotFound, show skip, API fast-skip)
and git checkpoints that survive parallel pushes from the Crunchyroll and Netflix runners."""
import os
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

from core import engine, gitsync, tmdb_web
from core.engine import Editor, Stop


class FakeCtx:
    def on(self, *_):
        pass


class FakeSession:
    def __init__(self):
        self.ctx = FakeCtx()
        self.relogins = self.recycles = 0

    def relogin(self):
        self.relogins += 1

    def recycle(self, reason):
        self.recycles += 1
        self.ctx = FakeCtx()


class FakeAPI:
    def __init__(self, done):
        self.done = done

    def episode_translations(self, tv, s, n):
        if (tv, s, n) in self.done:
            return {"translations": [{"iso_639_1": "ar", "iso_3166_1": "SA", "data": {"name": "x", "overview": "y"}}]}
        return {"translations": []}


def items(tv, n):
    return [{"key": "%s:1:%d:ar-SA" % (tv, i), "tv": tv, "s": 1, "n": i, "fields": {"name": "ع%d" % i, "overview": "و"},
             "canon": None, "src": "t"} for i in range(1, n + 1)]


class EditorTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.path = os.path.join(self.tmp, "synced.json")
        self.synced = {"episodes": {}}
        self.sess = FakeSession()
        p = mock.patch.object(Editor, "_sleep", lambda self, s: None)
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(shutil.rmtree, self.tmp)

    def editor(self, **kw):
        return Editor(None, self.synced, min_delay=0, max_delay=0, synced_path=self.path, session=self.sess, **kw)

    def test_fields_not_found_is_permanent_and_skips_only_that_show(self):
        def fake(ctx, tv, s, n, fields, lang, canon=None):
            if tv == 1:
                raise tmdb_web.FieldsNotFound("no form")
            return {"status": "filled", "filled": list(fields), "locked": []}
        ed = self.editor()
        with mock.patch.object(tmdb_web, "apply_edit", side_effect=fake):
            ed.run(1, items(1, 5))  # must not raise Stop
            ed.run(2, items(2, 2))
        self.assertEqual(ed.filled, 2)
        self.assertEqual(ed.failed, 3)  # show skipped after 3 failures in a row
        rec = self.synced["episodes"]["1:1:1:ar-SA"]
        self.assertEqual(rec["failures"], 3)
        self.assertTrue(rec["permanent"])
        self.assertNotIn("1:1:4:ar-SA", self.synced["episodes"])
        self.assertTrue(os.path.exists(self.path))

    def test_not_logged_in_relogs_instead_of_aborting(self):
        calls = {"n": 0}

        def fake(*a, **k):
            calls["n"] += 1
            if calls["n"] == 1:
                raise tmdb_web.NotLoggedIn()
            return {"status": "filled", "filled": ["name"], "locked": []}
        ed = self.editor()
        with mock.patch.object(tmdb_web, "apply_edit", side_effect=fake):
            ed.run(3, items(3, 2))
        self.assertEqual(self.sess.relogins, 1)
        self.assertEqual(ed.filled, 2)

    def test_rate_limit_backs_off_then_continues(self):
        calls = {"n": 0}

        def fake(*a, **k):
            calls["n"] += 1
            if calls["n"] <= 2:
                raise tmdb_web.RateLimited("429")
            return {"status": "filled", "filled": ["name"], "locked": []}
        ed = self.editor()
        with mock.patch.object(tmdb_web, "apply_edit", side_effect=fake), \
                mock.patch.object(Editor, "_sleep") as sl:
            ed.run(4, items(4, 1))
        self.assertEqual(ed.filled, 1)
        self.assertEqual([c.args[0] for c in sl.call_args_list], [30, 60])

    def test_persistent_rate_limit_stops(self):
        ed = self.editor()
        with mock.patch.object(tmdb_web, "apply_edit", side_effect=tmdb_web.RateLimited("429")):
            with self.assertRaises(Stop) as cm:
                ed.run(5, items(5, 1))
        self.assertEqual(cm.exception.reason, "rate_limited")

    def test_transient_errors_recycle_browser_then_stop_after_max(self):
        ed = self.editor()
        with mock.patch.object(tmdb_web, "apply_edit", side_effect=TimeoutError("Timeout 45000ms exceeded")):
            ed.run(6, items(6, 5))  # 3 in a row -> show skipped, browser recycled
            self.assertEqual(self.sess.recycles, 1)
            with self.assertRaises(Stop) as cm:
                ed.run(7, items(7, 5))
        self.assertEqual(cm.exception.reason, "too_many_errors")

    def test_api_fast_skip_does_not_open_browser(self):
        ed = self.editor(api=FakeAPI({(8, 1, 1)}))
        with mock.patch.object(tmdb_web, "apply_edit", return_value={"status": "filled", "filled": ["name"], "locked": []}) as ae:
            ed.run(8, items(8, 2))
        self.assertEqual(ae.call_count, 1)
        self.assertEqual(self.synced["episodes"]["8:1:1:ar-SA"]["status"], "complete")
        self.assertEqual(ed.attempted, 2)

    def test_periodic_recycle(self):
        ed = self.editor(recycle_every=2)
        with mock.patch.object(tmdb_web, "apply_edit", return_value={"status": "filled", "filled": ["name"], "locked": []}):
            ed.run(9, items(9, 5))
        self.assertEqual(self.sess.recycles, 2)


def git(cwd, *args, env=None):
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, env=env)
    if r.returncode:
        raise AssertionError("git %s: %s" % (args, r.stderr))
    return r.stdout


class GitSyncTest(unittest.TestCase):
    """Two runners push to the same main; the runner has NO git identity (like GitHub Actions)."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        env = dict(os.environ, HOME=self.tmp, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.path.join(self.tmp, "gc"))
        for k in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL", "EMAIL"):
            env.pop(k, None)
        self.env = env
        self.p = mock.patch.dict(os.environ, env, clear=True)
        self.p.start()
        self.addCleanup(self.p.stop)
        os.environ["COMMIT_STATE"] = "1"
        origin = os.path.join(self.tmp, "origin.git")
        git(self.tmp, "init", "-q", "--bare", "-b", "main", origin)
        seed = os.path.join(self.tmp, "seed")
        git(self.tmp, "clone", "-q", origin, seed)
        os.makedirs(os.path.join(seed, "state"))
        for f in ("state/synced.json", "state/netflix_synced.json", "docs.txt"):
            with open(os.path.join(seed, f), "w") as fh:
                fh.write("{}\n")
        git(seed, "add", "-A")
        git(seed, "-c", "user.name=s", "-c", "user.email=s@x", "commit", "-q", "-m", "seed")
        git(seed, "push", "-q", "origin", "HEAD:main")
        self.cr = os.path.join(self.tmp, "cr")
        self.nf = os.path.join(self.tmp, "nf")
        for d in (self.cr, self.nf):
            git(self.tmp, "clone", "-q", origin, d)
            git(d, "config", "user.useConfigOnly", "true")  # no identity can be guessed
        self.origin = origin

    def write(self, root, f, text):
        with open(os.path.join(root, f), "w") as fh:
            fh.write(text)

    def test_parallel_runners_both_push_without_identity(self):
        self.write(self.nf, "state/netflix_synced.json", '{"nf": 1}\n')
        with mock.patch.object(gitsync, "ROOT", self.nf), mock.patch.object(gitsync.time, "sleep"):
            self.assertTrue(gitsync.commit_state("nf", paths=["state/netflix_synced.json"]))
        # a manual commit lands too (like the dashboard commit at 10:10)
        self.write(self.nf, "docs.txt", "changed\n")
        git(self.nf, "-c", "user.name=m", "-c", "user.email=m@x", "commit", "-qam", "manual")
        git(self.nf, "push", "-q", "origin", "HEAD:main")
        # the Crunchyroll runner is behind: must rebase (needs identity) and push
        self.write(self.cr, "state/synced.json", '{"cr": 1}\n')
        with mock.patch.object(gitsync, "ROOT", self.cr), mock.patch.object(gitsync.time, "sleep"):
            self.assertTrue(gitsync.commit_state("cr", paths=["state/synced.json"]))
            self.write(self.cr, "state/synced.json", '{"cr": 2}\n')
            self.assertTrue(gitsync.commit_state("cr2", paths=["state/synced.json"]))
        log = git(self.origin, "log", "--format=%s", "main")
        self.assertIn("cr2 [skip ci]", log)
        self.assertIn("nf [skip ci]", log)
        self.assertIn("manual", log)
        self.assertEqual(git(self.origin, "show", "main:state/synced.json"), '{"cr": 2}\n')

    def test_stale_rebase_is_aborted_without_losing_state(self):
        self.write(self.nf, "docs.txt", "other\n")
        git(self.nf, "-c", "user.name=m", "-c", "user.email=m@x", "commit", "-qam", "other")
        git(self.nf, "push", "-q", "origin", "HEAD:main")
        self.write(self.cr, "docs.txt", "mine\n")  # conflicting commit -> rebase stops half way
        git(self.cr, "-c", "user.name=m", "-c", "user.email=m@x", "commit", "-qam", "conflict")
        r = subprocess.run(["git", "-c", "user.name=m", "-c", "user.email=m@x", "pull", "-q", "--rebase", "origin", "main"],
                           cwd=self.cr, capture_output=True, text=True)
        self.assertNotEqual(r.returncode, 0)
        self.write(self.cr, "state/synced.json", '{"cr": "latest"}\n')
        with mock.patch.object(gitsync, "ROOT", self.cr), mock.patch.object(gitsync.time, "sleep"):
            self.assertTrue(gitsync.commit_state("cr", paths=["state/synced.json"]))
        self.assertEqual(git(self.origin, "show", "main:state/synced.json"), '{"cr": "latest"}\n')


if __name__ == "__main__":
    unittest.main()
