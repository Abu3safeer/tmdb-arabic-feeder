import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.planner import title_similarity, verify  # noqa: E402
import run_plan  # noqa: E402


class VerifyTests(unittest.TestCase):
    def test_same_date_and_title(self):
        v, _ = verify({"air_date": "2020-10-06", "episode_number": 171, "title_en": "The Path to Black"},
                      {"air_date": "2020-10-06", "episode_number": 1, "name": "The Path to Black"}, "air_date")
        self.assertEqual(v, "verified")

    def test_same_date_different_title_and_number(self):
        v, _ = verify({"air_date": "2020-10-06", "episode_number": 5, "title_en": "A Totally Different Story"},
                      {"air_date": "2020-10-07", "episode_number": 9, "name": "Zzz"}, "air_date(closest)")
        self.assertEqual(v, "needs_review")

    def test_no_dates_needs_title(self):
        v, _ = verify({"air_date": None, "episode_number": 3, "title_en": ""},
                      {"air_date": None, "episode_number": 3, "name": "x"}, "number")
        self.assertEqual(v, "needs_review")

    def test_generic_titles_not_compared(self):
        self.assertIsNone(title_similarity("Episode 4", "Episode 4"))

    def test_run_plan_strict_entries_only(self):
        plan = {"lang": "ar-SA", "entries": [
            {"tmdb_tv": 1, "season": 1, "episode": 2, "cr_episode_id": "X", "ar_name": "عنوان", "ar_overview": "",
             "match_method": "air_date", "canon": None},
            {"tmdb_tv": 1, "season": 1, "episode": 3, "cr_episode_id": "Y", "ar_name": "أ", "ar_overview": "ب",
             "match_method": "air_date"}],
            "needs_review": [{"tmdb_tv": 1, "season": 1, "episode": 4}]}
        synced = {"episodes": {"1:1:3:ar-SA": {"status": "filled"}}}
        items = run_plan.plan_items(plan, synced)
        self.assertEqual([(i["s"], i["n"], sorted(i["fields"])) for i in items], [(1, 2, ["name"])])


if __name__ == "__main__":
    unittest.main()
