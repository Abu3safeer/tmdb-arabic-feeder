import json
import unittest
from unittest.mock import MagicMock, patch

import run_all_languages as ral
from core import movies as mv, tmdb_web


class MovieCleaningTest(unittest.TestCase):
    def test_keeps_genuine_arabic_and_drops_promos_and_echoes(self):
        work = {
            "titles": {
                "en": "The Great Escape",
                "ar": "الهروب الكبير",
                "fr": "The Great Escape",  # English echo -> dropped
                "de": "Gesprengte Ketten",
            },
            "descriptions": {
                "en": "Allied prisoners of war plan for several hundred of their number to escape from a German camp.",
                "ar": "يخطط أسرى الحرب من الحلفاء لعملية هروب جماعية جريئة من معسكر ألماني شديد الحراسة خلال الحرب العالمية الثانية.",
                "fr": "Allied prisoners of war plan for several hundred of their number to escape from a German camp.",
                "de": "Alliierte Kriegsgefangene planen eine waghalsige Massenflucht aus einem deutschen Lager im Zweiten Weltkrieg.",
            },
        }
        cleaned, dropped = mv.clean_movie_work(work)
        self.assertIn("ar-SA", cleaned)
        self.assertEqual(cleaned["ar-SA"][0], "الهروب الكبير")
        self.assertIn("أسرى الحرب", cleaned["ar-SA"][1])
        # French echoed English title and overview -> dropped completely
        self.assertNotIn("fr-FR", cleaned)
        self.assertIn("de-DE", cleaned)
        self.assertEqual(cleaned["de-DE"][0], "Gesprengte Ketten")
        self.assertGreater(dropped["overview:fr"] + dropped["echo_en_overview:fr"], 0)
        self.assertGreater(dropped["echo_en_title:fr"], 0)

    def test_drops_promo_and_wrong_script_in_arabic(self):
        work = {
            "titles": {"ar": "Fight Club", "en": "Fight Club"},
            "descriptions": {"ar": "شاهد الفيلم حصريا على منصة شاهد VIP الآن بجودة عالية."},
        }
        cleaned, _ = mv.clean_movie_work(work)
        self.assertNotIn("ar-SA", cleaned)


class MovieMatchingTest(unittest.TestCase):
    def _base_tm(self, **kw):
        d = {
            "id": 550,
            "titles": ["Fight Club", "نادي القتال"],
            "year": 1999,
            "runtime": 139,
            "language": "en",
            "cast": ["Brad Pitt", "Edward Norton", "Helena Bonham Carter", "Meat Loaf"],
            "directors": ["David Fincher"],
            "overviews": {"en": "An insomniac office worker forms an underground fight club."},
            "imdb_id": "tt0137523",
            "popularity": 80.0,
        }
        d.update(kw)
        return d

    def test_exact_match_with_cast_and_year(self):
        work = {
            "titles": {"en": "Fight Club", "ar": "نادي القتال"},
            "descriptions": {},
            "year": 1999,
            "runtime": 139,
            "cast": ["Brad Pitt", "Edward Norton"],
            "directors": ["David Fincher"],
            "arabic": False,
            "imdb_hints": set(),
        }
        ok, score, _ = mv.movie_identity(work, self._base_tm())
        self.assertTrue(ok)
        self.assertGreater(score, 80)

    def test_rejects_mismatched_elcinema_imdb_hint(self):
        # Even if elCinema gives tt0137523, wrong title + wrong year MUST be rejected
        work = {
            "titles": {"ar": "فيلم مختلف تماما", "en": "Completely Different Film"},
            "descriptions": {},
            "year": 2021,
            "runtime": 95,
            "cast": ["Ahmed Helmy", "Mona Zaki", "Karim Abdel Aziz", "Hend Sabry"],
            "directors": ["Marwan Hamed"],
            "arabic": True,
            "imdb_hints": {"tt0137523"},
        }
        ok, _, _ = mv.movie_identity(work, self._base_tm())
        self.assertFalse(ok)

    def test_accepts_verified_elcinema_imdb_hint(self):
        work = {
            "titles": {"ar": "نادي القتال"},
            "descriptions": {},
            "year": 1999,
            "runtime": None,
            "cast": [],
            "directors": [],
            "arabic": None,
            "imdb_hints": {"tt0137523"},
        }
        ok, _, note = mv.movie_identity(work, self._base_tm())
        self.assertTrue(ok)
        self.assertIn("imdb", note)

    def test_rejects_different_cast_and_runtime(self):
        work = {
            "titles": {"en": "Fight Club"},
            "descriptions": {},
            "year": 1999,
            "runtime": 88,
            "cast": ["Actor One", "Actor Two", "Actor Three", "Actor Four"],
            "directors": ["Other Director"],
            "arabic": None,
            "imdb_hints": set(),
        }
        ok, _, note = mv.movie_identity(work, self._base_tm(runtime=10))
        self.assertFalse(ok)
        self.assertIn("other cast", note)

    def test_ambiguous_candidates_rejected(self):
        work = {
            "titles": {"en": "The Return"},
            "descriptions": {},
            "year": 2020,
            "runtime": None,
            "cast": [],
            "directors": [],
            "arabic": None,
            "imdb_hints": set(),
        }
        c1 = self._base_tm(id=1, titles=["The Return"], year=2020, cast=[], directors=[], imdb_id=None, popularity=5.0)
        c2 = self._base_tm(id=2, titles=["The Return"], year=2020, cast=[], directors=[], imdb_id=None, popularity=4.0)
        picked, status, _ = mv.pick_movie_candidate(work, [c1, c2])
        self.assertIsNone(picked)
        self.assertEqual(status, "ambiguous")


class MovieGapsAndMergeTest(unittest.TestCase):
    def test_never_overwrites_existing_and_skips_original_lang_title(self):
        movie = {"id": 550, "original_language": "en"}
        live_tr = {
            "translations": [
                {"iso_639_1": "ar", "iso_3166_1": "SA", "data": {"title": "نادي القتال", "overview": ""}},
                {"iso_639_1": "fr", "iso_3166_1": "FR", "data": {"title": "Fight Club", "overview": "Deja present."}},
                {"iso_639_1": "en", "iso_3166_1": "US", "data": {"title": "", "overview": ""}},
            ]
        }
        texts = {
            "en-US": ["Fight Club", "English overview from platform."],
            "fr-FR": ["Club de Combat", "Autre description."],
            "ar-SA": ["عنوان آخر", "وصف عربي جديد للفيلم."],
        }
        missing = mv.movie_missing_items(movie, live_tr, texts)
        # Arabic prioritized first, only missing overview (title kept untouched!)
        self.assertEqual(list(missing.keys())[0], "ar-SA")
        self.assertEqual(missing["ar-SA"][0]["fields"], {"overview": "وصف عربي جديد للفيلم."})
        # French already has both title & overview -> skipped
        self.assertNotIn("fr-FR", missing)
        # English is original_language -> title skipped, only overview filled
        self.assertEqual(missing["en-US"][0]["fields"], {"overview": "English overview from platform."})

    def test_merge_movies_platform_priority(self):
        parts = [
            {"platform": "tod", "id": "t1", "texts": {"ar-SA": ("عنوان تود", "وصف تود")}},
            {"platform": "shahid", "id": "s1", "texts": {"ar-SA": ("عنوان شاهد", ""), "fr-FR": ("", "Desc FR")}},
        ]
        merged = mv.merge_movies(parts)
        self.assertEqual(list(merged.keys())[0], "ar-SA")
        self.assertEqual(merged["ar-SA"], ["عنوان شاهد", "وصف تود"])
        self.assertEqual(merged["fr-FR"], ["", "Desc FR"])


class MovieQueueAndWebEditTest(unittest.TestCase):
    def test_watcher_movie_queue_prioritizes_arabic_then_popularity(self):
        idx = {
            "10": {"popularity": 99.0, "missing": {"fr-FR": 1}, "digest": "a"},
            "20": {"popularity": 5.0, "missing": {"ar-SA": 2}, "digest": "b"},
            "30": {"popularity": 50.0, "missing": {"ar-SA": 1}, "digest": "c"},
            "40": {"popularity": 10.0, "missing": {}, "digest": "d"},
        }
        q = ral.watcher_movie_queue(idx, {}, "2026-12-28T20:00:00+00:00")
        self.assertEqual([x["id"] for x in q], ["movie:30", "movie:20", "movie:10"])

    def test_translate_redirect_supports_movie_and_tv(self):
        self.assertEqual(tmdb_web.translate_redirect("https://www.themoviedb.org/translate/movie/550-fight-club"), ("movie", "550"))
        self.assertEqual(tmdb_web.translate_redirect("https://www.themoviedb.org/translate/tv/123-show"), ("tv", "123"))
        self.assertIsNone(tmdb_web.translate_redirect("https://www.themoviedb.org/movie/550/edit?active_nav_item=translations"))

    def test_movie_field_selectors(self):
        self.assertEqual(tmdb_web.field_selectors("ar-SA", media="movie"), {"title": "#ar_SA_translated_title", "overview": "#ar_SA_overview"})
        self.assertEqual(tmdb_web.field_selectors("ar-SA", media="tv"), {"name": "#ar_SA_name", "overview": "#ar_SA_overview"})

    def test_language_editor_routes_movie_to_apply_movie_edit(self):
        ed = ral.LanguageEditor(MagicMock(), {"episodes": {}}, lang="ar-SA", state_writer=lambda s: None)
        with patch("core.tmdb_web.apply_movie_edit", return_value={"status": "filled", "filled": ["overview"]}) as m:
            res = ed._apply(550, {"movie": True, "fields": {"overview": "وصف عربي"}})
            self.assertEqual(res["status"], "filled")
            m.assert_called_once_with(ed.ctx, 550, {"overview": "وصف عربي"}, "ar-SA")

    def test_apply_movie_edit_mocked_no_overwrite_and_verify(self):
        vals = {"#ar_SA_title": "نادي القتال", "#ar_SA_overview": ""}

        class FakeLoc:
            def __init__(self, sel):
                self.sel = sel
                self.first = self
            def count(self):
                return 1 if self.sel in vals or self.sel == "#submit" else 0
            def is_disabled(self):
                return False
            def get_attribute(self, name):
                return None
            def input_value(self):
                return vals.get(self.sel, "")
            def scroll_into_view_if_needed(self):
                pass
            def click(self, **kw):
                pass
            def fill(self, v):
                vals[self.sel] = v

        page = MagicMock()
        page.url = "https://www.themoviedb.org/movie/550/edit?active_nav_item=translations&language=ar-SA"
        page.title.return_value = "Fight Club — Edit"
        page.locator.side_effect = lambda sel: FakeLoc(sel)
        page.evaluate.return_value = []
        resp = MagicMock(status=200)
        page.goto.return_value = resp
        ctx = MagicMock()
        ctx.new_page.return_value = page

        res = tmdb_web.apply_movie_edit(ctx, 550, {"title": "عنوان بديل", "overview": "وصف عربي جديد"}, "ar-SA")
        self.assertEqual(res["status"], "filled")
        # Title was already present on TMDB -> NOT overwritten! Only overview filled.
        self.assertEqual(res["filled"], ["overview"])
        self.assertEqual(vals["#ar_SA_title"], "نادي القتال")
        self.assertEqual(vals["#ar_SA_overview"], "وصف عربي جديد")


    def test_worker_show_movie_live_no_overwrite(self):
        item = {"id": "movie:550", "source": "movie", "sid": "550", "info": {"movie": 550, "digest": "abc"}, "rec": {}}
        w = ral.Worker(0, {"shows": [item], "config": {}}, 60, dry=True)
        w.remote = MagicMock()
        w.remote.watcher_movie_text.return_value = {
            "movie": 550,
            "name": "Fight Club",
            "original_language": "en",
            "texts": {"ar-SA": ["نادي القتال", "وصف عربي جديد للفيلم."]},
        }
        fake_tmdb = MagicMock()
        fake_tmdb.movie.return_value = {"id": 550, "title": "Fight Club", "original_language": "en", "popularity": 80.0}
        fake_tmdb.movie_translations.return_value = {
            "translations": [{"iso_639_1": "ar", "iso_3166_1": "SA", "data": {"title": "نادي القتال", "overview": ""}}]
        }
        with patch("run_all_languages.tmdb", return_value=fake_tmdb):
            rec = w.show(item)
        self.assertEqual(rec["status"], "partial")
        self.assertEqual(rec["left"], 1)
        self.assertEqual(rec["movie"], 550)
        self.assertEqual(rec["digest"], "abc")


if __name__ == "__main__":
    unittest.main()


class MovieOverrideTest(unittest.TestCase):
    def test_loads_verified_movie_links(self):
        import build_watcher_movies as bm
        links = bm.load_movie_overrides()
        self.assertEqual(len(links), 103)
        self.assertEqual(links["netflix:950149"], 807)
        self.assertTrue(all(isinstance(v, int) and v > 0 for v in links.values()))

    def test_missing_file_means_no_links(self):
        import build_watcher_movies as bm
        self.assertEqual(bm.load_movie_overrides("/nonexistent/overrides.json"), {})


class MovieEditPageFix(unittest.TestCase):
    def test_movie_edit_url_uses_primary_facts(self):
        # /movie/<id>/edit?active_nav_item=translations answers HTTP 404: movies have no translations tab.
        url = tmdb_web.MOVIE_EDIT_URL.format(movie=654028, lang="ar-SA")
        self.assertIn("active_nav_item=primary_facts", url)
        self.assertNotIn("active_nav_item=translations", url)

    def test_movies_failed_before_the_fix_are_due_again_once(self):
        idx = {"10": {"popularity": 5.0, "missing": {"ar-SA": 1}, "digest": "a"}}
        old = {"movie:10": {"status": "done", "rules": 3, "digest": "a", "filled": 0,
                            "failed": {"movie:10:ar-SA": 3}, "next_check": "2099-01-01T00:00:00+00:00"}}
        q = ral.watcher_movie_queue(idx, old, "2026-12-30T07:00:00+00:00")
        self.assertEqual([x["id"] for x in q], ["movie:10"])
        fixed = {"movie:10": dict(old["movie:10"], rules=ral.MOVIE_EDIT_FIX)}
        self.assertEqual(ral.watcher_movie_queue(idx, fixed, "2026-12-30T07:00:00+00:00"), [])
        clean = {"movie:10": dict(old["movie:10"], failed={})}
        self.assertEqual(ral.watcher_movie_queue(idx, clean, "2026-12-30T07:00:00+00:00"), [])
