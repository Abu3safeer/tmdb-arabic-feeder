import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sources import crunchyroll as cr
from core import matching
from core.state import SyncState
from core.textclean import clean_text, is_generic_title, usable_overview, usable_title
from core.tmdb_api import existing_translation, fields_to_fill
from core import tmdb_web

HERE = os.path.dirname(os.path.abspath(__file__))
NOW = datetime(2026, 12, 12, 0, 0, tzinfo=timezone.utc)


def tep(s, e, air):
    return {"season_number": s, "episode_number": e, "air_date": air}


class TextCleanTests(unittest.TestCase):
    def test_bidi_marks_and_spaces(self):
        self.assertEqual(clean_text("\u202bسيفي   يشتعل\u202c  "), "سيفي يشتعل")

    def test_urls_removed(self):
        self.assertEqual(clean_text("ملخص الحلقة هنا https://example.com/x للمزيد"), "ملخص الحلقة هنا للمزيد")

    def test_promo_tags_removed_but_text_kept(self):
        self.assertEqual(clean_text("[جديد] يقين"), "يقين")
        self.assertEqual(clean_text("NEW: اقتحام الدهليز"), "اقتحام الدهليز")
        self.assertEqual(clean_text("حلم جديد"), "حلم جديد")  # real word kept

    def test_generic_titles_rejected(self):
        for t in ("الحلقة 10", "حلقة ١٢", "Episode 23", "EP 4"):
            self.assertTrue(is_generic_title(t), t)
            self.assertEqual(usable_title(t), "")
        self.assertEqual(usable_title("مأدبة"), "مأدبة")

    def test_non_arabic_rejected(self):
        self.assertEqual(usable_title("I'll Set You Free"), "")
        self.assertEqual(usable_overview("Only-child Ito's life changes overnight when her mother remarries."), "")
        ov = "تفشل خطة ساتوكو وشينبي بعد خروج نيتوبي عن السيطرة"
        self.assertEqual(usable_overview(ov), ov)

    def test_multiline_overview(self):
        self.assertEqual(clean_text("سطر أول  \r\n\r\n  سطر ثاني"), "سطر أول\nسطر ثاني")


class MatchingTests(unittest.TestCase):
    def test_air_date_beats_season_numbers(self):
        # Crunchyroll says S3E59 (absolute), TMDB keeps it as S1E59? no: S2E11
        eps = [tep(2, 10, "2026-12-04"), tep(2, 11, "2026-12-11"), tep(2, 12, "2026-12-18")]
        m, e = matching.match_episode(eps, 3, 59, "2026-12-11")
        self.assertEqual((m, e["season_number"], e["episode_number"]), ("air_date", 2, 11))

    def test_tolerance_two_days(self):
        eps = [tep(1, 5, "2026-12-09"), tep(1, 6, "2026-12-16")]
        m, e = matching.match_episode(eps, 1, 5, "2026-12-11", tol_days=2)
        self.assertEqual(e["episode_number"], 5)
        m, e = matching.match_episode([tep(1, 5, "2026-12-08")], 1, 9, "2026-12-11", tol_days=2)
        self.assertIsNone(m)

    def test_double_episode_day_uses_number(self):
        eps = [tep(1, 1, "2026-10-02"), tep(1, 2, "2026-10-02"), tep(1, 3, "2026-10-09")]
        m, e = matching.match_episode(eps, 1, 2, "2026-10-02")
        self.assertEqual(e["episode_number"], 2)

    def test_ambiguous_same_day(self):
        eps = [tep(1, 1, "2026-10-02"), tep(1, 2, "2026-10-02")]
        m, why = matching.match_episode(eps, 1, 7, "2026-10-02")
        self.assertIsNone(m)
        self.assertIn("ambiguous", why)

    def test_number_fallback_when_tmdb_has_no_date(self):
        eps = [tep(1, 9, "2026-12-01"), tep(1, 10, None)]
        m, e = matching.match_episode(eps, 1, 10, "2026-12-11")
        self.assertEqual((m, e["episode_number"]), ("number", 10))

    def test_number_rejected_when_dates_disagree(self):
        eps = [tep(1, 10, "2025-03-01")]
        m, _ = matching.match_episode(eps, 1, 10, "2026-12-11")
        self.assertIsNone(m)

    def test_specials_ignored(self):
        eps = [tep(0, 1, "2026-12-11"), tep(1, 4, "2026-12-11")]
        m, e = matching.match_episode(eps, 1, 4, "2026-12-11")
        self.assertEqual(e["season_number"], 1)

    def test_absolute_numbering(self):
        eps = [tep(1, i, None) for i in range(1, 13)] + [tep(2, 1, "2026-12-11")]
        m, e = matching.match_episode(eps, 1, 13, None)
        self.assertEqual((m, e["season_number"], e["episode_number"]), ("absolute", 2, 1))

    def test_candidate_seasons_limits_calls(self):
        tv = {"seasons": [{"season_number": n, "air_date": "20%02d-01-01" % (10 + n)} for n in range(0, 9)]}
        self.assertEqual(matching.candidate_seasons(tv, 1, "2026-12-11"), [8, 7, 6, 1])
        self.assertEqual(matching.candidate_seasons(tv, 1, "2026-12-11", forced_season=3), [3])

    def test_show_ranking_prefers_jp_animation(self):
        res = [
            {"id": 1, "name": "Firefly Wedding", "genre_ids": [18], "origin_country": ["US"], "first_air_date": "2019-01-01"},
            {"id": 2, "name": "Firefly Wedding", "genre_ids": [16, 18], "origin_country": ["JP"], "first_air_date": "2026-10-09"},
            {"id": 3, "name": "Fireflies", "genre_ids": [16], "origin_country": ["JP"], "first_air_date": "2010-01-01"},
        ]
        ranked = matching.rank_candidates(res, "Firefly Wedding", "2026-12-11")
        self.assertEqual(ranked[0][2]["id"], 2)

    def test_future_show_penalised(self):
        res = [{"id": 9, "name": "Red River", "genre_ids": [16], "origin_country": ["JP"], "first_air_date": "2027-04-01"},
               {"id": 8, "name": "Red River", "genre_ids": [16], "origin_country": ["JP"], "first_air_date": "2026-07-01"}]
        self.assertEqual(matching.rank_candidates(res, "Red River", "2026-12-08")[0][2]["id"], 8)

    def test_search_queries(self):
        qs, year = matching.search_queries("Magic Knight Rayearth (2026)", "magic-knight-rayearth-2026")
        self.assertEqual(year, 2026)
        self.assertEqual(qs[0], "Magic Knight Rayearth")

    def test_show_map_overrides(self):
        sm = {"firefly-wedding": 111, "TOUGEN ANKI": {"tmdb_id": 222, "season": 1}, "Red River": None}
        self.assertEqual(matching.lookup_override(sm, {"series_slug": "firefly-wedding"}), (True, 111, None))
        self.assertEqual(matching.lookup_override(sm, {"series_slug": "x", "series_title": "TOUGEN ANKI"}), (True, 222, 1))
        self.assertEqual(matching.lookup_override(sm, {"series_slug": "red-river", "series_title": "Red River"}), (True, None, None))
        self.assertEqual(matching.lookup_override(sm, {"series_slug": "tougen-anki", "series_title": "tougen anki"}), (True, 222, 1))
        self.assertEqual(matching.lookup_override(sm, {"series_slug": "nope", "series_title": "Nope"}), (False, None, None))


class NoOverwriteTests(unittest.TestCase):
    payload = {"translations": [
        {"iso_3166_1": "AE", "iso_639_1": "ar", "data": {"name": "اسم إماراتي", "overview": ""}},
        {"iso_3166_1": "SA", "iso_639_1": "ar", "data": {"name": "عنوان موجود", "overview": ""}},
        {"iso_3166_1": "US", "iso_639_1": "en", "data": {"name": "Existing", "overview": "x"}},
    ]}

    def test_existing_translation_exact_country(self):
        self.assertEqual(existing_translation(self.payload, "ar-SA"), ("عنوان موجود", ""))
        self.assertEqual(existing_translation(self.payload, "ar-AE"), ("اسم إماراتي", ""))
        self.assertEqual(existing_translation({"translations": []}, "ar-SA"), ("", ""))

    def test_only_missing_fields(self):
        ex = existing_translation(self.payload, "ar-SA")
        self.assertEqual(fields_to_fill(ex, "عنوان جديد", "ملخص جديد"), {"overview": "ملخص جديد"})

    def test_nothing_when_complete(self):
        self.assertEqual(fields_to_fill(("أ", "ب"), "ج", "د"), {})

    def test_force_overwrites(self):
        self.assertEqual(fields_to_fill(("أ", "ب"), "ج", "د", force=True), {"name": "ج", "overview": "د"})

    def test_respects_fill_switches_and_empty_source(self):
        self.assertEqual(fields_to_fill(("", ""), "ج", "د", fill_title=False), {"overview": "د"})
        self.assertEqual(fields_to_fill(("", ""), "", "د"), {"overview": "د"})


class StateTests(unittest.TestCase):
    def test_record_and_persist(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "state", "synced.json")
            st = SyncState(p)
            k = st.key(1, 2, 3, "ar-SA")
            self.assertFalse(st.is_done(k))
            st.record(k, "filled", filled=["name"])
            self.assertTrue(SyncState(p).is_done(k))
            st.cache_show("GT1", 99, "X")
            self.assertEqual(SyncState(p).cached_show("GT1")["tmdb_id"], 99)

    def test_failures_retry_then_stop(self):
        with tempfile.TemporaryDirectory() as d:
            st = SyncState(os.path.join(d, "s.json"))
            k = "1:1:1:ar-SA"
            st.record(k, "failed", error="x")
            self.assertFalse(st.is_done(k, max_failures=3))
            st.record(k, "failed")
            st.record(k, "failed")
            self.assertTrue(st.is_done(k, max_failures=3))

    def test_corrupt_file_recovered(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "s.json")
            with open(p, "w") as f:
                f.write("{broken")
            st = SyncState(p)
            self.assertEqual(st.data["episodes"], {})
            self.assertTrue(os.path.exists(p + ".corrupt"))


class CrunchyrollTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(os.path.join(HERE, "fixtures", "browse_sample.json"), encoding="utf-8") as f:
            cls.items = cr.extract_items(json.load(f))

    def test_parse_real_sample(self):
        self.assertGreater(len(self.items), 5)
        it = self.items[0]
        for k in ("series_title", "series_slug", "season_number", "episode_number", "title", "description", "air_date", "release"):
            self.assertIn(k, it)
        self.assertRegex(it["air_date"], r"^\d{4}-\d{2}-\d{2}$")

    def test_never_dates_ignored(self):
        self.assertIsNone(cr.parse_dt("9998-11-30T17:45:00.000Z"))

    def test_filter_recent_dedupes_dubs_and_drops_old(self):
        rec = cr.filter_recent(self.items, lookback_hours=72, max_air_age_days=10, now=NOW)
        keys = [(r["series_id"], r["season_number"], r["episode_number"]) for r in rec]
        self.assertEqual(len(keys), len(set(keys)))
        for r in rec:
            self.assertGreaterEqual(r["air_date"], "2026-12-02")
        titles = {r["series_title"] for r in rec}
        self.assertNotIn("Fafner", titles)  # old specials newly added are not "new episodes"
        self.assertIn("TOUGEN ANKI", titles)

    def test_prefers_arabic_original_version(self):
        a = {"cr_id": "A", "series_id": "S", "season_number": 1, "episode_number": 1, "title": "Episode 1",
             "description": "", "air_date": "2026-12-11", "release": "2026-12-11T15:00:00+00:00",
             "audio_locale": "en-US", "original_audio": "ja-JP", "series_title": "X", "series_slug": "x"}
        b = dict(a, cr_id="B", title="يقين", audio_locale="ja-JP")
        rec = cr.filter_recent([a, b], now=NOW)
        self.assertEqual([r["cr_id"] for r in rec], ["B"])


class WebTests(unittest.TestCase):
    def test_edit_url_and_selectors(self):
        self.assertEqual(tmdb_web.edit_url(1, 2, 3, "ar-SA"),
                         "https://www.themoviedb.org/tv/1/season/2/episode/3/edit?active_nav_item=primary_facts&language=ar-SA")
        self.assertEqual(tmdb_web.field_selectors("ar-SA"), {"name": "#ar_SA_name", "overview": "#ar_SA_overview"})

    def test_placeholder_episode_names(self):
        for t in ("الحلقة 149", "الحلقة ١٤٩", "Episode 12", " حلقة 3 "):
            self.assertTrue(tmdb_web.is_placeholder(t), t)
        for t in ("شيئان علينا إيجادهما", "الحلقة الأخيرة", ""):
            self.assertFalse(tmdb_web.is_placeholder(t), t)

    def test_placeholder_counts_as_missing(self):
        self.assertEqual(fields_to_fill(("الحلقة 149", ""), "عنوان", "ملخص"), {"name": "عنوان", "overview": "ملخص"})
        self.assertEqual(fields_to_fill(("", ""), "Episode 5", "ملخص"), {"overview": "ملخص"})



class SpecialSkipTests(unittest.TestCase):
    def test_black_clover_ova_is_special(self):
        ova = {"season_number": 5, "episode_number": 1, "episode_label": "SP",
               "season_title": "Black Clover", "air_date": "2018-11-25"}
        self.assertTrue(matching.is_special(ova))
        for ep in ({"season_number": 1, "episode_number": None}, {"season_number": 1, "episode_number": 0},
                   {"season_number": 2, "episode_number": 3, "season_title": "Black Clover OVA"},
                   {"season_number": 2, "episode_number": 3, "episode_label": "12.5"},
                   {"season_number": 1, "episode_number": 2, "is_special": True}):
            self.assertTrue(matching.is_special(ep), ep)

    def test_regular_episode_not_special(self):
        self.assertFalse(matching.is_special({"season_number": 1, "episode_number": 66, "episode_label": "66",
                                              "season_title": "Black Clover"}))
        self.assertFalse(matching.is_special({"season_number": 2, "episode_number": 4, "episode_label": ""}))

    def test_matcher_refuses_numberless_special(self):
        eps = [tep(1, 59, "2018-11-27"), tep(1, 58, "2018-11-20")]
        m, why = matching.match_episode(eps, 5, None, "2018-11-25", 2)
        self.assertIsNone(m)
        self.assertIn("special", why)

    def test_normalize_marks_sp(self):
        item = {"type": "episode", "id": "X", "title": "t", "episode_metadata": {
            "series_id": "S", "episode": "SP", "episode_number": 1, "season_number": 5}}
        self.assertTrue(cr.normalize_item(item)["is_special"])


class CanonTests(unittest.TestCase):
    def test_canon_values(self):
        self.assertEqual(tmdb_web.CANON_VALUES, ("canon", "mixed", "filler", "recap"))
        self.assertIsNone(tmdb_web._apply_canon(None, None))
        self.assertIsNone(tmdb_web._apply_canon(None, "bogus"))

if __name__ == "__main__":
    unittest.main()
