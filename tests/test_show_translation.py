import unittest

from core import tmdb_web


class TranslateRedirectTest(unittest.TestCase):
    def test_detects_translate_redirect(self):
        self.assertEqual(tmdb_web.translate_redirect_show(
            "https://www.themoviedb.org/translate/tv/118610-blue-reflection-ray?language=ar-SA"), "118610")
        self.assertEqual(tmdb_web.translate_redirect_show(
            "https://www.themoviedb.org/translate/tv/46195?language=ar-SA"), "46195")

    def test_edit_page_is_not_a_redirect(self):
        self.assertIsNone(tmdb_web.translate_redirect_show(
            "https://www.themoviedb.org/tv/287011/season/1/episode/1/edit?active_nav_item=primary_facts&language=ar-SA"))
        self.assertIsNone(tmdb_web.translate_redirect_show(""))
        self.assertIsNone(tmdb_web.translate_redirect_show(None))

    def test_show_translation_missing_is_not_fields_not_found(self):
        self.assertFalse(issubclass(tmdb_web.ShowTranslationMissing, tmdb_web.FieldsNotFound))


if __name__ == "__main__":
    unittest.main()
