"""Shahid artwork index reader/filter and the verified platform -> TMDB links."""
import json
import os
import sqlite3
import tempfile
import unittest

import build_watcher_text as bw
from core import movies as mv, shahid_index as si, watcher as wr


def make_db(path):
    db = sqlite3.connect(path)
    db.executescript("""
    create table titles (id integer primary key, type text, title_ar text, title_en text, description_ar text, description_en text,
                         year integer, dialect_ar text, available integer);
    create table episodes (id integer primary key, title_id integer, season_id integer, season_number text, episode_number integer,
                           title_ar text, title_en text, description_ar text, description_en text, release_date text, duration integer, available integer);
    create table people (title_id integer, name_ar text, name_en text, role text);
    """)
    db.executemany("insert into titles values (?,?,?,?,?,?,?,?,?)", [
        (1, "SERIES", "البرنس", "Al Prince", "قصة البرنس", "Prince story", 2020, "مصري", 1),
        (2, "PROGRAM", "بستان السيرة", "Bostan Al Seerah", "برنامج عن السيرة", "", 2021, "العربية الفصحى", 1),
        (3, "SERIES", "محذوف", "Removed", "x", "", 2020, "", 0),
        (4, "MOVIE", "فيلم", "Film", "x", "", 2020, "", 1),
    ])
    db.executemany("insert into episodes values (?,?,?,?,?,?,?,?,?,?,?,?)", [
        (11, 1, 10, "1", 1, "البرنس موسم 1 حلقة 1", "The Beginning", "<p>يبدأ رضوان رحلته بعد وفاة والده ويواجه إخوته في صراع طويل.</p>", "", None, 3000, 1),
        (12, 1, 10, "1", 2, "الانتقام", None, "الانتقام", "Hamada gets arrested and Fathi learns about the plan.", None, 3000, 1),
        (13, 1, 10, "1", 3, "الحلقة الأخيرة من الصراع", None, "", "", None, 3000, 0),
        (21, 2, 20, "1", 1, "مقدمة", None, "مقدمة", "", None, 400, 1),
        (31, 3, 30, "1", 1, "عنوان حقيقي", None, "", "", None, 400, 1),
    ])
    db.execute("insert into people values (2, 'فيصل الكاف', 'Faisal Al Kaf', 'presenter')")
    db.commit()
    db.close()


class Labels(unittest.TestCase):
    def test_generated_and_composite_labels(self):
        for t in ["الحلقة 3", "حلقة", "البرنس موسم 1 حلقة 1", "دريفن الحلقة 7", "العرضحالجي الموسم 1 كليب 4",
                  "صدى الملاعب موسم 2024 حلق169", "موسم 2026 حلقة 2 الأخبارMBC", "سكرايب الحلقة 13 sub", "03-12-2024", "الأخيرة", "Finale"]:
            self.assertTrue(si.label(t), t)

    def test_real_titles_stay(self):
        for t in ["الاحتفال بالأرض", "نصف النهائي 2", "حلقة إضافية: مثل آبائنا", "الحلقة الأولى: العائلة والثقة",
                  "Finale: Five Senses", "مقدمة", "ميثاق النبيين", "The Beginning"]:
            self.assertFalse(si.label(t), t)


class Reader(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.d.name, "i.sqlite")
        make_db(self.path)
        self.index = si.read(self.path)

    def tearDown(self):
        self.d.cleanup()

    def test_only_available_tv_titles(self):
        self.assertEqual(sorted(self.index["titles"]), ["1", "2"])
        self.assertEqual(self.index["movies"], 1)
        self.assertEqual([e["id"] for e in self.index["episodes"]["1"]], [11, 12])  # episode 13 is not available

    def work(self):
        return {"platform": "shahid", "id": "1", "titles": {"ar": "البرنس", "en": "Al Prince"}, "descriptions": {},
                "seasons": [{"id": "10", "number": 1, "year": None, "descriptions": {}, "episodes": [
                    {"id": "11", "n": 1, "titles": {}, "descriptions": {}, "date": "", "secs": 0},
                    {"id": "12", "n": 2, "titles": {"ar": "عنوان شاهد"}, "descriptions": {}, "date": "", "secs": 0}]}],
                "years": {2020}, "arabic": True, "cast": [], "directors": []}

    def test_fills_only_missing_text_and_skips_labels(self):
        w = self.work()
        filled = si.enrich([w], self.index)
        self.assertEqual(w["descriptions"]["ar"], "قصة البرنس")
        e1, e2 = w["seasons"][0]["episodes"]
        self.assertNotIn("ar", e1["titles"])  # composite label
        self.assertEqual(e1["titles"]["en"], "The Beginning")
        self.assertEqual(e1["descriptions"]["ar"], "يبدأ رضوان رحلته بعد وفاة والده ويواجه إخوته في صراع طويل.")  # no HTML
        self.assertEqual(e2["titles"]["ar"], "عنوان شاهد")  # Watcher-Data stays
        self.assertNotIn("ar", e2["descriptions"])  # the description only repeats the title
        self.assertEqual(e2["descriptions"]["en"], "Hamada gets arrested and Fathi learns about the plan.")
        self.assertEqual(filled["show_description_ar"], 1)

    def test_new_shows_not_in_watcher_data(self):
        new = si.new_works(self.index, {"1", "3", "4"})
        self.assertEqual([w["id"] for w in new], ["2"])
        self.assertEqual(new[0]["seasons"][0]["episodes"][0]["titles"], {"ar": "مقدمة"})
        self.assertIn("Faisal Al Kaf", new[0]["cast"])
        self.assertTrue(new[0]["from_index"])

    def test_watcher_text_is_never_lost(self):
        before = {"en-US": {"show": ("Live Sessions", ""), "e1": ("A", "B")}}
        after = {"ar-SA": {"show": ("جلسات", "")}, "en-US": {"e1": ("A2", "")}}
        kept = bw.keep_texts(before, after)
        self.assertEqual(kept["en-US"]["show"], ("Live Sessions", ""))
        self.assertEqual(kept["en-US"]["e1"], ("A2", "B"))
        self.assertEqual(kept["ar-SA"]["show"], ("جلسات", ""))


class Overrides(unittest.TestCase):
    def test_file_is_clean_and_consistent(self):
        data = json.load(open(bw.OVERRIDES, encoding="utf-8"))
        shows = data["shows"]
        self.assertEqual(len(shows), 223)  # 115 earlier links + 108 found through the public FileBot alias lists
        for key, v in shows.items():
            platform, wid = key.split(":")
            self.assertIn(platform, wr.PLATFORMS)
            self.assertTrue(wid.isalnum())  # Prime Video ids are letters and digits
            self.assertIsInstance(v["tv"], int)
        self.assertNotIn("shahid:1032314", shows)  # TMDB page describes another story
        movies = data["movies"]
        self.assertEqual(len(movies), 103)
        for key, v in movies.items():
            platform, wid = key.split(":")
            self.assertIn(platform, mv.PLATFORMS)
            self.assertTrue(wid.isalnum())
            self.assertIsInstance(v["movie"], int)

    def test_override_changes_the_fingerprint(self):
        w = {"titles": {}, "years": set(), "seasons": []}
        self.assertNotEqual(bw.fingerprint(w), bw.fingerprint(w, 74775))

    def test_override_decides_the_show_without_search(self):
        w = {"platform": "shahid", "id": "1", "titles": {"ar": "س"}, "descriptions": {}, "years": {2015}, "arabic": True, "cast": [], "directors": [],
             "seasons": [{"id": "s", "number": 1, "year": None, "descriptions": {},
                          "episodes": [{"id": "e%d" % n, "n": n, "titles": {}, "descriptions": {}, "date": "", "secs": 0} for n in range(1, 4)]}]}
        show = {"id": 74775, "name": "X", "popularity": 1.0, "language": "ar", "translations": {}, "groups": [],
                "seasons": {1: [{"n": n, "name": "", "date": ""} for n in range(1, 4)]}}

        class TM:
            def structure(self, tv):
                return show if tv == 74775 else None

        from unittest import mock
        with mock.patch.object(bw, "find", side_effect=AssertionError("search must not run")):
            rec = bw.decide(TM(), w, (), 74775)
        self.assertEqual((rec["status"], rec["tv"], rec["override"]), ("matched", 74775, True))
        self.assertEqual(rec["fp"], bw.fingerprint(w, 74775))
        self.assertEqual(bw.decide(TM(), w, (), 1)["status"], "unmatched")


if __name__ == "__main__":
    unittest.main()
