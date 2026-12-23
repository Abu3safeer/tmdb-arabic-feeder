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
if __name__ == "__main__":
    unittest.main()
