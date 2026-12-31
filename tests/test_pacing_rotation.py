import unittest

from core import pacing


def stretch(n, profile, saved=20000, fields=30000, closed=True, hours=3, retry=9 * 3600):
    return {"started_at": "2027-01-%02dT%02d:00:00+00:00" % (1 + n // 2, (n % 2) * 12), "runs": ["r%d" % n],
            "profile": profile, "saved": saved, "fields": fields, "closed": closed,
            "duration_minutes": hours * 60, "retry_after_seconds": retry}


class Rotation(unittest.TestCase):
    def run_stretch(self, control, n, profile=None, closed=True, **kw):
        """Plan chooses, then the stretch runs with that profile and (usually) ends in a cooldown."""
        chosen = pacing.choose(control)
        stretches = control.setdefault("stretches", [])
        if stretches and not stretches[-1]["closed"]:
            stretches[-1].update(closed=closed)
        else:
            stretches.append(stretch(n, profile or chosen["name"], closed=closed, **kw))
        return chosen

    def test_profiles(self):
        self.assertEqual([pacing.profile(n)["workers"] for n in "ABCD"], [19, 19, 12, 19])
        self.assertEqual((pacing.profile("B")["min_delay"], pacing.profile("B")["post_submit_wait"]), (6.0, 4.0))
        self.assertEqual((pacing.profile("D")["min_delay"], pacing.profile("D")["max_delay"]), (3.0, 8.0))
        self.assertTrue(all(p["workers"] <= pacing.MAX_WORKERS for p in pacing.PROFILES.values()))

    def test_first_round_changes_profile_every_block_and_ignores_old_stretches(self):
        control = {"daily": {"2026-12-30": 45267}, "stretches": [stretch(0, None), stretch(1, None)]}
        seen = []
        for n in range(2, 2 + 6 * 4):
            seen.append(self.run_stretch(control, n)["name"])
        self.assertEqual(seen, ["A"] * 6 + ["B"] * 6 + ["C"] * 6 + ["D"] * 6)
        self.assertEqual(control["daily"], {"2026-12-30": 45267})

    def test_open_stretch_keeps_its_profile_and_is_not_counted(self):
        control = {}
        for n in range(6):
            self.run_stretch(control, n)
        # 6 closed A stretches: the next stretch starts block B only once the last A stretch is closed
        control["stretches"].append(stretch(6, "A", closed=False))
        self.assertEqual(pacing.choose(control)["name"], "A")
        self.assertEqual(control["pacing_rotation"]["in_block"], 6)
        control["stretches"][-1]["closed"] = True
        self.assertEqual(pacing.choose(control)["name"], "B")

    def test_choosing_twice_does_not_count_twice(self):
        control = {}
        self.run_stretch(control, 0)
        pacing.choose(control)
        pacing.choose(control)
        self.assertEqual(control["pacing_rotation"]["in_block"], 1)

    def test_after_first_round_best_is_used_and_others_are_retested(self):
        control = {}
        n = 0
        for _ in range(24):
            self.run_stretch(control, n)
            n += 1
        # make C clearly the best: more fields in the same time
        for r in control["pacing_rotation"]["results"]["C"]:
            r["fields"] = 45000
        names = []
        for _ in range(6 * 8):
            for r in control["pacing_rotation"]["results"]["C"]:
                r["fields"] = 45000          # C stays clearly the best, also after its later stretches
            names.append(self.run_stretch(control, n)["name"])
            n += 1
        blocks = [names[i] for i in range(0, len(names), 6)]
        self.assertEqual(blocks[:3], ["C", "C", "C"])
        self.assertNotEqual(blocks[3], "C")          # exploration block
        self.assertEqual(blocks[4:7], ["C", "C", "C"])
        self.assertNotEqual(blocks[7], "C")
        self.assertNotEqual(blocks[3], blocks[7])      # the other profiles take turns
        self.assertEqual(control["pacing_rotation"]["best"], "C")

    def test_score_uses_saves_when_fields_are_missing(self):
        rows = [stretch(0, "A", fields=None), stretch(1, "B")]
        rot = {"A": [{"saved": 100, "fields": None, "seconds": 43200}], "B": [{"saved": 100, "fields": 150, "seconds": 43200}]}
        self.assertEqual({v["unit"] for v in pacing.score(rot).values()}, {"saves"})
        rot["A"][0]["fields"] = 120
        self.assertEqual({v["unit"] for v in pacing.score(rot).values()}, {"fields"})

    def test_results_survive_when_old_stretches_drop_out(self):
        control = {}
        for n in range(20):
            self.run_stretch(control, n)
            control["stretches"] = control["stretches"][-12:]
        results = control["pacing_rotation"]["results"]
        self.assertEqual(sorted(results), ["A", "B", "C", "D"])
        self.assertEqual(len(results["A"]), 6)

    def test_score_counts_the_cooldown_in_the_12h_rate(self):
        # 12000 fields in 3 h of work + 9 h cooldown = 12000 per 12 h
        rot = {}
        pacing.remember(rot, stretch(0, "A", fields=12000))
        s = pacing.score(rot["results"])["A"]
        self.assertEqual(s["per_12h"], 12000.0)


if __name__ == "__main__":
    unittest.main()


class PlanAndFinish(unittest.TestCase):
    def test_plan_uses_profile_workers_and_passes_pacing_to_workers(self):
        import os, tempfile
        from unittest import mock
        import run_all_languages as ral
        from core import mlstate as st
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"GITHUB_OUTPUT": d + "/out"}), \
                mock.patch.object(ral, "build_queue", return_value=[{"id": "x%d" % i, "source": "watcher", "sid": str(i),
                                                                     "info": {}, "rec": {}} for i in range(40)]), \
                mock.patch.object(ral, "crunchyroll_series", return_value={}), \
                mock.patch.object(ral, "fresh_series", return_value={}), \
                mock.patch.object(ral, "popularity", return_value={}), \
                mock.patch.object(ral, "mix", side_effect=lambda q, *a, **k: q), \
                mock.patch.object(st, "watcher_ready", return_value=({}, {})), \
                mock.patch.object(st, "watcher_movies_ready", return_value={}), \
                mock.patch.object(st, "text_ready", return_value={}):
            st.write_json(d + "/control.json", {"daily": {"2026-12-30": 5},
                                               "pacing_rotation": {"profile": "C", "mode": "first_round", "in_block": 0,
                                                                    "blocks_done": 2, "counted": [], "last_block": {"A": 1, "B": 2}}})
            from unittest.mock import Mock
            ral.cmd_plan(Mock(state=d, workers=19, only="", out=d + "/q"))
            out = open(d + "/out").read()
            self.assertIn("workers=[0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11]", out)
            self.assertIn("profile=C", out)
            self.assertIn("min_delay=3.0", out)
            q = st.read_json(d + "/q/0.json", {})
            self.assertEqual(q["pacing"]["name"], "C")
            self.assertEqual(q["pacing"]["workers"], 12)
            self.assertEqual(st.read_json(d + "/control.json", {})["daily"], {"2026-12-30": 5})


class StretchRecord(unittest.TestCase):
    def m(self, worker, **kw):
        base = {"worker": worker, "run_id": "1", "started_at": "2026-12-31T09:30:00+00:00",
                "ended_at": "2026-12-31T12:00:00+00:00", "saved": 10, "fields": 15, "profile": "D",
                "min_delay": 3.0, "max_delay": 8.0, "post_submit_wait": 2.5, "stop": "deadline"}
        base.update(kw)
        return base

    def test_profile_and_fields_are_recorded(self):
        import run_all_languages as ral
        c = {}
        s = ral.record_stretch(c, [self.m(0), self.m(1)], False)
        self.assertEqual((s["profile"], s["fields"], s["saved"], s["worker_count"]), ("D", 30, 20, 2))
        s = ral.record_stretch(c, [self.m(0, run_id="2", started_at="2026-12-31T12:01:00+00:00",
                                          ended_at="2026-12-31T13:00:00+00:00", first_429_at="2026-12-31T12:50:00+00:00")], True)
        self.assertEqual(len(c["stretches"]), 1)
        self.assertEqual((s["fields"], s["closed"]), (45, True))

    def test_old_open_stretch_continues_when_max_delay_appears(self):
        import run_all_languages as ral
        c = {"stretches": [{"started_at": "2026-12-31T09:25:00+00:00", "runs": ["0"], "saved": 5, "active_minutes": 10,
                            "pacing": {"min_delay": 3.0, "post_submit_wait": 2.5}, "workers": {}, "closed": False,
                            "retry_after_seconds": None, "first_429_at": None}]}
        old = self.m(0, min_delay=3.0, profile=None)
        old.pop("max_delay"), old.pop("fields")
        s = ral.record_stretch(c, [old], False)
        self.assertEqual(len(c["stretches"]), 1)
        self.assertNotIn("fields", s)
        new = self.m(0, run_id="3", profile="A", max_delay=3.0)
        s = ral.record_stretch(c, [new], False)
        self.assertEqual(len(c["stretches"]), 1)
        self.assertEqual(s["profile"], "A")
