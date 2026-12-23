import os, tempfile, unittest
from core import shards as sh

class T(unittest.TestCase):
    def test_disjoint(self):
        for n in (2, 3, 4):
            owner = {}
            for tv in range(1, 5000):
                ks = [k for k in range(n) if sh.owns(tv, k, n)]
                self.assertEqual(len(ks), 1)
    def test_merge_keeps_filled(self):
        f = {"status": "filled", "updated_at": "1"}
        self.assertEqual(sh.merge_record(f, {"status": "failed", "failures": 1})["status"], "filled")
        self.assertEqual(sh.merge_record({"status": "failed"}, f)["status"], "filled")
    def test_writer_only_changes(self):
        with tempfile.TemporaryDirectory() as d:
            old = sh.ROOT
            try:
                sh.ROOT = d
                w = sh.ShardWriter("crunchyroll", 0, 2)
                merged = {"episodes": {"1:1:1:ar-SA": {"status": "filled"}}}
                w.snapshot(merged)
                merged["episodes"]["2:1:1:ar-SA"] = {"status": "filled"}
                w(merged)
                data = sh.load_json(w.path, {})
                self.assertEqual(list(data["episodes"]), ["2:1:1:ar-SA"])
            finally:
                sh.ROOT = old

class Split(unittest.TestCase):
    def test_parts_cover_every_show_once(self):
        from core import split
        loads = {tv: tv % 40 + 1 for tv in range(3, 2000, 9)}
        for parts in ([0], [0, 1], [0, 2], [1, 2, 4]):
            assign, heavy = split.balance(loads, parts)
            sp = {"gen": 1, "parts": max(parts) + 1, "assign": assign}
            for tv in loads:
                self.assertIn(split.part_of(tv, sp), parts)
            self.assertLess(heavy - sum(loads.values()) / len(parts), 41)

    def test_handoff(self):
        from core import split
        live = lambda r: False
        old = {0: {"state": "running", "run_id": 1}}
        self.assertEqual(split.blockers(2, 9, 1, 1, old, live), [0])  # old owner of the whole shard
        self.assertEqual(split.blockers(2, 9, 1, 1, old, lambda r: True), [])  # its run is over
        self.assertEqual(split.blockers(2, 9, 1, 1, {0: {"state": "running", "split_gen": 1}}, live), [])
        self.assertEqual(split.blockers(2, 9, 0, 2, {1: {"state": "waiting_handoff", "split_gen": 1}}, live), [1])
        self.assertEqual(split.blockers(2, 9, 0, 2, {1: {"state": "stopped_split_changed", "split_gen": 1}}, live), [])

    def test_choose_splits(self):
        import split_manager as m
        loads = {0: {i * 2: 20 for i in range(40)}, 1: {1: 30}}
        busy = {("netflix", 0, 0), ("netflix", 1, 0)}
        g = {0: {"split_gen": 0}, 1: {"split_gen": 0}}
        self.assertEqual(m.choose_splits(None, loads, 2, busy, 2, {0: {0: {}}, 1: {0: {}}}), {})
        self.assertEqual(m.choose_splits(None, loads, 2, busy, 2, {0: g, 1: g}), {0: [0, 1, 2]})
        self.assertEqual(m.choose_splits(None, loads, 2, {("netflix", 0, 1)}, 1, {0: g, 1: g}), {0: [0, 1]})


if __name__ == "__main__":
    unittest.main()
