import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.tmdb_api import fields_to_fill  # noqa: E402
from core.tmdb_web import is_placeholder  # noqa: E402
from core.textclean import usable_title  # noqa: E402
from sources.netflix import season_number  # noqa: E402
import build_netflix_plans as bp  # noqa: E402


class NetflixTests(unittest.TestCase):
    def test_placeholders(self):
        for t in ("حلقة 1", "الحلقة 1", "Episode 1", "حلقة ١٢", " الحلقة 149 "):
            self.assertTrue(is_placeholder(t), t)
        self.assertFalse(is_placeholder("حلقة الوداع"))
        self.assertEqual(usable_title("حلقة 1"), "")

    def test_generic_title_never_written_but_overview_is(self):
        f = fields_to_fill(("", ""), "حلقة 1", "ينضم كيث إلى مكتب التحقيقات الملكي لاستقصاء جريمة قتل.")
        self.assertEqual(sorted(f), ["overview"])

    def test_season_number(self):
        self.assertEqual(season_number({"title": "Season 3"}, 1), 3)
        self.assertEqual(season_number({"title": "موسم 2: الاستمرارية"}, 1), 2)
        self.assertEqual(season_number({"title": "Limited Series"}, 1), 1)

    def test_mapping_exact_structure(self):
        nf = {"seasons": [{"season_number": 1, "episodes": [
            {"title_en": "The Vanishing", "episode_number": 1}, {"title_en": "The Weirdo", "episode_number": 2},
            {"title_en": "Holly, Jolly", "episode_number": 3}]}]}
        tm = [{"s": 1, "n": 1, "name": "Chapter One: The Vanishing", "air_date": ""},
              {"s": 1, "n": 2, "name": "Chapter Two: The Weirdo", "air_date": ""},
              {"s": 1, "n": 3, "name": "Chapter Three: Holly, Jolly", "air_date": ""}]
        pick = bp.choose_mapping(bp.map_episodes(bp.flatten(nf), tm, nf), strong_show=False)
        self.assertIsNotNone(pick)
        self.assertEqual(len(pick[1]), 3)

    def test_mapping_rejects_wrong_show(self):
        nf = {"seasons": [{"season_number": 1, "episodes": [
            {"title_en": "Alpha Strike", "episode_number": 1}, {"title_en": "Beta Wave", "episode_number": 2}]}]}
        tm = [{"s": 1, "n": 1, "name": "Pilot", "air_date": ""}, {"s": 1, "n": 2, "name": "Homecoming", "air_date": ""}]
        self.assertIsNone(bp.choose_mapping(bp.map_episodes(bp.flatten(nf), tm, nf), strong_show=True))

    def test_generic_titles_need_strong_show_and_exact_structure(self):
        nf = {"seasons": [{"season_number": 1, "episodes": [{"title_en": "Episode %d" % i, "episode_number": i} for i in range(1, 4)]}]}
        tm = [{"s": 1, "n": i, "name": "Episode %d" % i, "air_date": ""} for i in range(1, 4)]
        self.assertIsNone(bp.choose_mapping(bp.map_episodes(bp.flatten(nf), tm, nf), strong_show=False))
        self.assertIsNotNone(bp.choose_mapping(bp.map_episodes(bp.flatten(nf), tm, nf), strong_show=True))


if __name__ == "__main__":
    unittest.main()
