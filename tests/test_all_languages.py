from datetime import timedelta
import json
import os
import tempfile
import unittest
from unittest import mock

import run_all_languages as ral
from core import langs, mlstate as st, multilang as ml, tmdb_web
from core.engine import BrowserSession, Editor, Stop

yes = lambda loc, text: True  # noqa: E731


class NothingLeftOut(unittest.TestCase):
    EN = {"a": ("Adrift?", "Seven children are taken to another world and meet monsters."), "b": ("The Dark Tower", "They climb it."),
          "c": ("Farewell, my friend", "A sad day for all.")}
    IT = {"a": ("Alla deriva? L'isola dell'avventura!", ""), "b": ("La torre oscura della citt\u00e0", ""), "c": ("Addio, amico mio carissimo", "")}

    def kept(self, **raw):
        raw = {k.replace("_", "-"): v for k, v in raw.items()}
        return langs.genuine_texts(dict({"en-US": self.EN, "xx-XX": self.EN}, **raw))[0]

    def test_language_with_titles_only(self):
        self.assertEqual(self.kept(it_IT=self.IT)["it-IT"]["b"], ("La torre oscura della citt\u00e0", ""))

    def test_titles_answered_in_another_language_are_not_used(self):
        self.assertNotIn("ca-ES", self.kept(it_IT=self.IT, ca_ES=self.IT))
        self.assertNotIn("pl-PL", self.kept(pl_PL=self.IT))
        self.assertNotIn("tr-TR", self.kept(tr_TR=self.EN))

    def test_untitled_is_not_a_title(self):
        self.assertEqual(langs.usable_title("Senza titolo"), "")
        self.assertEqual(langs.usable_title("Il titolo perduto"), "Il titolo perduto")

    def test_chinese_the_detector_calls_wu(self):
        t = "\u8ddf\u8457\u4e3b\u6301\u7fa4\u99ac\u53ef\u4ed5\u5e15\u514b\u65af\u4e00\u982d\u683d\u9032\u6050\u6016\u4e16\u754c\u3002"
        self.assertTrue(langs.looks_like("zh-TW", t))
        self.assertFalse(langs.looks_like("ja-JP", t))
        self.assertFalse(langs.looks_like("zh-CN", "\u305d\u308c\u306f\u6050\u6016\u306e\u4e16\u754c\u3067\u3059\u3002"))

    def test_portuguese_summary_in_the_spanish_list(self):
        pt = ("Setsuna e Towa contratam Moroha para ajudar a matar Zero. O trio rastreia Zero com sucesso, "
              "mas Riku tente impedi-las.")
        self.assertTrue(langs.wrong_language("es-MX", pt))
        self.assertFalse(langs.wrong_language("pt-BR", pt))
        self.assertFalse(langs.wrong_language("es-MX", "Shion y Ranga se enfrentan a Razul mientras Rimuru idea una forma de salvar a Chloe y Hinata."))

    def test_sibling_answers_are_left_out_item_by_item(self):
        br = {i: ("Titulo %d" % i, "resumo %d" % i) for i in range(12)}
        pt = dict(br)
        pt[3] = ("Titulo novo", "resumo de Portugal")
        kept = langs._drop_sibling_answers(pt, br)
        self.assertEqual({i: v for i, v in kept.items() if v[0] or v[1]}, {3: pt[3]})
        for i in (4, 5, 6):  # adapted throughout: what is equal is right in both
            pt[i] = ("Titulo %d" % i, "adaptado %d" % i)
        self.assertEqual(langs._drop_sibling_answers(pt, br), pt)

    def test_title_that_lost_its_outer_quotes(self):
        self.assertEqual(langs.usable_title('El Santa negro" / "Coqueteo inverso" / "Intercambio'), '"El Santa negro" / "Coqueteo inverso" / "Intercambio"')
        for t in ('"A" / "B"', 'The "Big" One', '"Uno" y "Dos"', 'Say "yes" / "no" now'):
            self.assertEqual(langs.usable_title(t), t)


class ShortNetworkFailures(unittest.TestCase):
    def test_timeouts_are_tried_again(self):
        import requests
        from unittest import mock
        import build_all_crunchyroll_plans as cr
        from core import tmdb_api
        ok = mock.Mock(status_code=200, headers={})
        ok.json.return_value = {"data": [1]}
        for mod, call in ((cr, lambda: self._cr(cr).get("/x")), (tmdb_api, lambda: tmdb_api.TMDB("k", pause=0).get("/x"))):
            with mock.patch.object(mod.time, "sleep"), \
                    mock.patch.object(requests.Session, "request", side_effect=[requests.ReadTimeout("t"), requests.ConnectionError("c"), ok]):
                self.assertEqual(call(), {"data": [1]})
            with mock.patch.object(mod.time, "sleep"), \
                    mock.patch.object(requests.Session, "request", side_effect=requests.ReadTimeout("t")):
                self.assertRaises(requests.ReadTimeout, call)

    @staticmethod
    def _cr(cr):
        c = cr.CR()
        c.tok, c.t = "token", cr.time.time()
        return c


class Genuine(unittest.TestCase):
    def run_it(self, raw, detector=yes):
        return langs.genuine_texts(raw, detector)

    def test_mark_typed_at_the_wrong_end_of_right_to_left_text(self):
        self.assertEqual(langs.clean("!هجوم مضاد! معركة جديدة"), "هجوم مضاد! معركة جديدة!")
        self.assertEqual(langs.clean(".נער יוצא לדרך"), "נער יוצא לדרך.")
        for same in ("هجوم مضاد!", "...ثم عاد", "!هجوم!", "¡Hola!", ".hack"):
            self.assertEqual(langs.clean(same), same)

    def test_fallbacks_are_never_kept(self):
        en = {"1": ("The Battle Begins", "Asta trains with Nacht and the Magic Knights.")}
        ar = {"1": ("بداية المعركة", "يتدرب أستا مع ناخت وفرسان السحر في القاعة.")}
        es = {"1": ("Comienza la guerra", "Ha llegado el momento del asalto final contra el enemigo.")}
        texts, dropped = self.run_it({"xx-XX": ar, "en-US": en, "ar-SA": ar, "es-ES": es, "hi-IN": en, "sk-SK": ar, "ca-ES": es})
        self.assertEqual(set(texts), {"en-US", "ar-SA", "es-ES"})
        self.assertEqual(set(dropped), {"hi-IN", "sk-SK", "ca-ES"})

    def test_english_title_inside_translated_show(self):
        en = {"1": ("Pilot", "A long English overview of the first one."), "2": ("Home", "A long English overview of the second.")}
        de = {"1": ("Pilot", "Eine lange deutsche Beschreibung der Folge."), "2": ("Zuhause", en["2"][1])}
        texts, _ = self.run_it({"xx-XX": en, "en-US": en, "de-DE": de})
        self.assertEqual(texts["de-DE"], {"1": ("", de["1"][1]), "2": ("Zuhause", "")})

    def test_sibling_copy(self):
        en = {"1": ("A", "English overview text of this episode.")}
        tw = {"1": ("開戰", "為了救回被帶走的團長，兵分多路展開反擊。")}
        texts, dropped = self.run_it({"en-US": en, "zh-TW": tw, "zh-HK": tw})
        self.assertIn("zh-TW", texts)
        self.assertEqual(dropped["zh-HK"], "copy of the sibling language")

    def test_sibling_overviews_but_own_titles(self):
        en = {"1": ("Guts", "English overview text of the first one."), "2": ("Orphans", "English overview text of the second.")}
        br = {"1": ("Guts", "O bombeiro enfrenta os seus demonios pessoais e a memoria de um primo."),
              "2": ("Orphans", "Um bombeiro aposentado revela ser gay e agita o departamento.")}
        pt = {"1": ("Coragem", br["1"][1]), "2": ("Orfaos", br["2"][1])}
        texts, dropped = self.run_it({"en-US": en, "pt-BR": br, "pt-PT": pt})
        self.assertEqual(texts["pt-PT"], {"1": ("Coragem", ""), "2": ("Orfaos", "")})
        self.assertNotIn("pt-PT", dropped)
        texts, dropped = self.run_it({"en-US": en, "zh-TW": {"1": ("勇氣", "為了救回被帶走的團長，兵分多路展開反擊。")},
                                     "zh-HK": {"1": ("Guts", "為了救回被帶走的團長，兵分多路展開反擊。")}})
        self.assertEqual(dropped.get("zh-HK"), "copy of the sibling language")  # an English title is not its own

    def test_wrong_language_rejected(self):
        en = {"1": ("A", "English overview text of this episode.")}
        texts, dropped = self.run_it({"en-US": en, "ca-ES": {"1": ("Comienza", "Ha llegado el momento del asalto final.")}},
                                     lambda loc, text: loc == "en-US")
        self.assertEqual(dropped, {"ca-ES": "text is in another language"})

    def test_generic_titles(self):
        for t in ("Episode 1", "1. díl", "Folge 12", "Επεισόδιο 3", "פרק 1", "एपिसोड 1", "エピソード1", "第1話", "1화", "第 1 集", "ตอน 1",
                  "1. Bölüm", "Tập 1", "1 эпизод", "الحلقة 5", "12", "...", "1. epizóda"):
            self.assertTrue(langs.is_generic(t), t)
        for t in ("Episode of Bardock", "Chapter 1: Home", "86 días", "개전", "第1話 旅立ち", "Part of Me"):
            self.assertFalse(langs.is_generic(t), t)

    def test_cut_text_and_dub_notice(self):
        self.assertEqual(langs.usable_overview("a" * 392 + "..."), "")
        self.assertEqual(langs.usable_overview("[Polski lektor dostępny] Po pokonaniu Króla Demonów wracają."), "Po pokonaniu Króla Demonów wracają.")


class NeverOverwrite(unittest.TestCase):
    def test_empty_fields(self):
        idx = ml.translations_index({"translations": [
            {"iso_639_1": "de", "iso_3166_1": "DE", "data": {"name": "Folge 1", "overview": ""}},
            {"iso_639_1": "nb", "iso_3166_1": "NO", "data": {"name": "Tittel", "overview": "Tekst"}}]})
        self.assertEqual(ml.empty_fields(idx, "de-DE", "Neu", "Text"), {"overview": "Text"})  # any stored title stays
        self.assertEqual(ml.empty_fields(idx, "no-NO", "Ny", "Ny tekst"), {})
        self.assertEqual(ml.empty_fields(idx, "fr-FR", "Titre", ""), {"name": "Titre"})

    def test_live_form_is_read_right_before_the_save(self):
        loc = mock.MagicMock()
        loc.count.return_value = 0
        loc.first.is_disabled.return_value = False
        loc.first.get_attribute.return_value = None
        loc.first.input_value.return_value = "Von jemand anderem"
        page = mock.MagicMock(url="https://www.themoviedb.org/tv/1/season/1/episode/1/edit")
        page.title.return_value = "x"
        page.locator.return_value = loc
        page.goto.return_value.status = 200
        ctx = mock.MagicMock()
        ctx.new_page.return_value = page
        res = tmdb_web.apply_edit(ctx, 1, 1, 1, {"name": "Neu", "overview": "Text"}, "de-DE")
        self.assertEqual(res["status"], "complete")
        loc.first.fill.assert_not_called()

    def test_saved_items_are_remembered_while_the_api_lags(self):
        import time
        self.assertEqual(ral.recent_only({"a": time.time() - 60, "b": time.time() - 20 * 3600}).keys(), {"a"})

    def test_show_title_is_not_a_placeholder(self):
        with mock.patch.object(tmdb_web, "_apply_at") as f:
            tmdb_web.apply_show_edit(None, 5, {"name": "x"}, "de-DE")
        self.assertFalse(f.call_args.kwargs["placeholders"])
        self.assertIn("language=de-DE", f.call_args.args[2])

    def test_missing_items(self):
        api = mock.Mock()
        api.episode_translations.return_value = {"translations": []}
        api.tv_translations.return_value = {"translations": []}
        texts = {"es-419": {ml.SHOW: ("Título", "Resumen"), "a": ("Uno", "Texto uno")}, "ar-SA": {ml.SHOW: ("عنوان", "وصف"), "a": ("", "وصف حلقة")},
                 "ja-JP": {ml.SHOW: ("題", "説明")}}
        out, n = ml.missing_items(lambda: api, {"id": 9, "original_language": "ja"}, [("a", 1, 1)], texts)
        self.assertEqual(n, 1)
        self.assertEqual([p["key"] for p in out["es-MX"]], ["9:show:es-MX", "9:1:1:es-MX"])
        self.assertEqual([p["key"] for p in out["ar-SA"]], ["9:1:1:ar-SA"])  # Arabic show text is written elsewhere
        self.assertEqual(out["ja-JP"][0]["fields"], {"overview": "説明"})


class Mapping(unittest.TestCase):
    def test_only_sure_pairs(self):
        def e(i, n, title, air):
            return {"cr_id": i, "season_number": 1, "episode_number": n, "episode_label": str(n), "title": title, "air_date": air, "season_title": "S"}
        tm = [{"season_number": 1, "episode_number": 1, "name": "Alpha", "air_date": "2020-01-01"},
              {"season_number": 1, "episode_number": 2, "name": "Beta road", "air_date": "2020-01-08"}]
        pairs, stats = ml.map_crunchyroll([e("a", 1, "Alpha", "2020-01-01"), e("b", 2, "Something else entirely", "2020-01-08"),
                                           e("c", 9, "Nowhere", "2021-01-01")], tm)
        self.assertEqual(pairs, [("a", 1, 1)])
        self.assertEqual((stats["unsure"], stats["unmatched"]), (1, 1))


class Unattended(unittest.TestCase):
    def test_queue_order_and_due(self):
        now = "2026-01-10T00:00:00+00:00"
        shows = {"crunchyroll:done": {"status": "done", "next_check": "2026-02-01", "checked_at": "2026-01-01", "rules": ral.RULES},
                 "crunchyroll:newep": {"status": "done", "next_check": "2026-02-01", "checked_at": "2026-01-01", "rules": ral.RULES},
                 "netflix:part": {"status": "partial", "next_check": "2026-01-01", "checked_at": "2026-01-01"}}
        q = ral.build_queue({"done": {}, "newep": {}, "fresh": {}}, {"part": {}, "x": {}}, shows, {"newep": "2026-01-09"}, {}, now)
        self.assertEqual([x["id"] for x in q], ["crunchyroll:newep", "crunchyroll:fresh", "netflix:part", "netflix:x"])
        lots = ral.split(q, 3, 60)
        self.assertEqual(sorted(x["id"] for lot in lots for x in lot), sorted(x["id"] for x in q))

    def test_unread_shows_do_not_wait_behind_the_whole_catalog(self):
        err = {"status": "error", "next_check": "2026-01-01", "checked_at": "2026-01-01"}
        shows = {"crunchyroll:e": dict(err, filled=0), "crunchyroll:half": dict(err, filled=5),
                 "crunchyroll:later": dict(err, next_check="2026-02-01")}
        pop = {"crunchyroll:e": 9, "crunchyroll:new": 5}
        q = ral.build_queue({"new": {}, "e": {}, "half": {}, "later": {}}, {}, shows, {}, pop, "2026-01-10")
        self.assertEqual([x["id"] for x in q], ["crunchyroll:half", "crunchyroll:e", "crunchyroll:new"])
        self.assertLess(ral.next_check({"status": "error", "errors": 1}), st.after(hours=2))
        self.assertGreater(ral.next_check({"status": "error", "errors": 2}), st.after(hours=11))

    def test_netflix_advances_beside_crunchyroll_and_new_rules_reopen_done_shows(self):
        shows = {"crunchyroll:a": {"status": "done", "next_check": "2026-02-01", "checked_at": "2026-01-01"},
                 "crunchyroll:b": {"status": "done", "next_check": "2026-02-01", "checked_at": "2026-01-01", "rules": ral.RULES}}
        q = ral.build_queue({k: {} for k in "abcd"}, {"n": {}, "m": {}}, shows, {}, {}, "2026-01-10")
        self.assertEqual([x["id"] for x in q], ["crunchyroll:a", "crunchyroll:c", "netflix:m", "crunchyroll:d", "netflix:n"])

    def netflix_worker(self, visible, ahead=None):
        w = self.worker()
        w._nf = mock.Mock()
        w._nf.show.return_value = {"seasons": [{"video_id": i, "season_number": i, "episodes": [{"x": 1}]} for i in visible]} if visible else None
        w.remote = mock.Mock()
        w.remote.netflix_text.return_value = ahead
        return w

    def test_part_of_a_netflix_show_is_not_the_show(self):
        item = {"id": "netflix:5", "sid": "5", "source": "netflix", "info": {"season_ids": [1, 2]}, "rec": {}}
        for visible in ([], [2]):
            rec = self.netflix_worker(visible).show(item)
            self.assertEqual((rec["status"], rec["tries"]), ("not_here", 1))
        self.assertEqual(self.netflix_worker([]).show(dict(item, info={"season_ids": []}))["status"], "no_episodes")

    def test_text_read_ahead_is_used(self):
        nf = {"seasons": [{"video_id": 1, "episodes": [{"netflix_id": 7}]}]}
        raw = {"en-US": {7: ("A", "b"), "show": ("S", "")}}
        ahead = st.unpack_text(st.pack_text(nf, raw))
        self.assertEqual(ahead, (nf, raw))
        w = self.netflix_worker([], ahead)
        item = {"id": "netflix:5", "sid": "5", "source": "netflix", "info": {"season_ids": [1]}, "rec": {}}
        import build_netflix_plans as nfp
        found = {"tv_id": 3, "tv": {"id": 3}, "pairs": [({"netflix_id": 7}, {"s": 1, "n": 1})]}
        with mock.patch.object(nfp, "resolve_show", return_value=(found, [])), mock.patch.object(nfp, "flatten"):
            self.assertEqual(w.read(item), ({"id": 3}, [(7, 1, 1)], raw, {"pairs": 1}))

    def test_hidden_shows_are_due_when_their_text_arrives(self):
        r = {"next_check": "2027-01-01", "checked_at": "2026-01-01", "rules": 3}
        shows = {"netflix:a": dict(r, status="not_here"), "netflix:b": dict(r, status="not_here"),
                 "netflix:c": dict(r, status="no_episodes", rules=2), "netflix:d": dict(r, status="no_episodes")}
        q = ral.build_queue({}, {k: {} for k in "abcd"}, shows, {}, {}, "2026-01-10", {"a"})
        self.assertEqual([x["sid"] for x in q], ["a", "c"])

    def test_one_unreachable_source_does_not_stop_the_other(self):
        w = self.worker()
        w.data = {"shows": [{"id": "n%d" % i, "source": "netflix"} for i in range(5)] + [{"id": "c", "source": "crunchyroll"}]}
        w.show = mock.Mock(side_effect=lambda it: {"id": it["id"], "status": "error" if it["source"] == "netflix" else "done"})
        self.assertEqual(w.run(), "source_unavailable")
        self.assertEqual([c.args[0]["id"] for c in w.show.call_args_list], ["n0", "n1", "n2", "c"])

    def test_long_retry_after_stops_at_once(self):
        ed = Editor(None, {"episodes": {}}, state_writer=lambda s: None)
        ed._sleep = mock.Mock()
        ed._on_resp(mock.Mock(status=429, url="https://www.themoviedb.org/x", headers={"retry-after": "27000"}))
        with self.assertRaises(Stop):
            ed._rate_backoff()
        ed._sleep.assert_not_called()
        self.assertEqual(ed.retry_after, 27000)

    def worker(self):
        w = ral.Worker("0", {"shows": []}, 10)
        w.editor = ral.LanguageEditor(None, {"episodes": {}}, state_writer=lambda s: None, on_save=w.on_save, min_delay=0, max_delay=0)
        return w

    def test_stop_in_the_middle_keeps_the_rest(self):
        w = self.worker()
        plans = [{"key": "1:1:%d:de-DE" % n, "s": 1, "n": n, "fields": {"overview": "t"}} for n in (1, 2, 3)]
        w.editor.max_episodes = 2
        rec = {"id": "netflix:1", "filled": 0, "failed": {}, "recent": {}}
        with mock.patch.object(tmdb_web, "apply_edit", return_value={"status": "filled", "filled": ["overview"]}):
            with self.assertRaises(Stop):
                w.write(1, {"de-DE": plans}, rec)
        self.assertEqual((rec["status"], rec["left"], rec["filled"]), ("partial", 1, 2))
        self.assertIn("next_check", rec)
        self.assertEqual(set(rec["recent"]), {"1:1:1:de-DE", "1:1:2:de-DE"})

    def test_stop_before_the_first_save_is_not_done(self):
        w = self.worker()
        w.editor.deadline = 1
        rec = {"id": "netflix:1", "filled": 0, "failed": {}, "recent": {}}
        with self.assertRaises(Stop):
            w.write(1, {"de-DE": [{"key": "1:1:1:de-DE", "s": 1, "n": 1, "fields": {"overview": "t"}}]}, rec)
        self.assertEqual((rec["status"], rec["left"]), ("partial", 1))

    def test_show_with_only_failures_waits(self):
        now = st.iso(st.utcnow())
        self.assertGreater(ral.next_check({"status": "partial", "stuck": True}), st.after(hours=11))
        self.assertLessEqual(ral.next_check({"status": "partial"})[:16], st.after(minutes=1)[:16])
        w = self.worker()
        w.editor._sleep = w.editor._recycle = lambda *a: None
        rec = {"id": "netflix:1", "filled": 0, "failed": {}, "recent": {}, "checked_at": now}
        with mock.patch.object(tmdb_web, "apply_edit", side_effect=tmdb_web.FieldsNotFound("no form")):
            w.write(1, {"de-DE": [{"key": "1:1:%d:de-DE" % n, "s": 1, "n": n, "fields": {"overview": "t"}} for n in range(9)]}, rec)
        self.assertEqual((rec["status"], rec["stuck"], rec["left"]), ("partial", True, 6))

    def test_show_whose_saves_keep_failing_does_not_end_the_worker(self):
        w = self.worker()
        w.remote.put = lambda *a, **k: None
        w.remote.cooldown_reported = lambda: False
        w.data = {"shows": [{"id": "netflix:%d" % n, "source": "netflix"} for n in (1, 2, 3, 4)]}
        seen = []

        def fake_show(item):
            seen.append(item["id"])
            rec = {"id": item["id"], "source": "netflix", "status": "partial", "filled": 0, "left": 5}
            w.records[item["id"]] = rec
            if item["id"] == "netflix:1":
                w.editor.consecutive = 6
                raise Stop("too_many_errors")
            if item["id"] == "netflix:3":
                w.editor.filled += 4
                rec.update(status="done", filled=4, left=0)
            return rec

        w.show = fake_show
        self.assertEqual(w.run(), "finished")
        self.assertEqual(seen, ["netflix:1", "netflix:2", "netflix:3", "netflix:4"])
        self.assertTrue(w.records["netflix:1"]["stuck"])
        self.assertGreater(w.records["netflix:1"]["next_check"], st.after(hours=11))
        self.assertEqual(w.editor.consecutive, 0)

    def test_two_shows_whose_saves_keep_failing_in_a_row_stop_the_worker(self):
        w = self.worker()
        w.remote.put = lambda *a, **k: None
        w.remote.cooldown_reported = lambda: False
        w.data = {"shows": [{"id": "netflix:%d" % n, "source": "netflix"} for n in (1, 2, 3)]}
        seen = []

        def fake_show(item):
            seen.append(item["id"])
            rec = {"id": item["id"], "source": "netflix", "status": "partial", "filled": 0, "left": 5}
            w.records[item["id"]] = rec
            raise Stop("too_many_errors")

        w.show = fake_show
        with self.assertRaises(Stop) as cm:
            w.run()
        self.assertEqual(cm.exception.reason, "too_many_errors")
        self.assertEqual(seen, ["netflix:1", "netflix:2"])

    def test_rate_limit_on_the_login_page_is_respected(self):
        page = mock.MagicMock(url="https://www.themoviedb.org/login")
        page.goto.return_value = mock.Mock(status=429, headers={"retry-after": "27000"})
        ctx = mock.MagicMock()
        ctx.new_page.return_value = page
        s = BrowserSession(None)
        with mock.patch("core.engine.open_browser", return_value=(mock.MagicMock(), ctx)), \
                mock.patch.dict(os.environ, {"TMDB_USERNAME": "u", "TMDB_PASSWORD": "p"}), mock.patch("core.engine.time.sleep"):
            with self.assertRaises(Stop) as c:
                s.recycle("first login")
        self.assertEqual((c.exception.reason, s.retry_after, page.goto.call_count), ("rate_limited", 27000, 1))

    def test_one_failed_login_does_not_pause_the_others(self):
        for touched in (True, False):
            with tempfile.TemporaryDirectory() as d, mock.patch.object(ral, "ROOT", d), \
                    mock.patch.dict(os.environ, {"GITHUB_OUTPUT": d + "/out"}):
                st.write_json(d + "/s/login/1.json", {"at": "x"})
                if touched:
                    os.makedirs(d + "/s/w")
                    with open(d + "/s/w/0.jsonl", "w") as f:
                        f.write(st.dump_lines([{"id": "a", "status": "done", "checked_at": st.iso(st.utcnow()), "filled": 2}]))
                ral.cmd_finish(mock.Mock(state=d + "/s"))
                self.assertEqual("cooldown_until" in st.read_json(d + "/s/control.json", {}), not touched)
                # a login pause is a cooldown too: the next run is started and waits for it to end
                self.assertIn("again=true", open(d + "/out").read())

    def test_unreachable_source_leaves_the_other_shows(self):
        w = self.worker()
        w.editor = None
        w.data = {"shows": [{"id": "netflix:%d" % n, "source": "netflix"} for n in range(9)]}
        w.show = lambda item: {"id": item["id"], "source": "netflix", "status": "error", "errors": 1}
        self.assertEqual(w.run(), "source_unavailable")
        self.assertEqual(len(w.records), 3)

    def test_failures_are_counted_then_left(self):
        w = self.worker()
        w.editor._sleep = w.editor._recycle = lambda *a: None
        rec = {"id": "netflix:1", "filled": 0, "failed": {}, "recent": {}}
        plan = {"key": "1:1:1:de-DE", "s": 1, "n": 1, "fields": {"overview": "t"}}
        for expected in ("partial", "partial", "done"):
            with mock.patch.object(tmdb_web, "apply_edit", side_effect=RuntimeError("save not confirmed")):
                w.write(1, {"de-DE": [plan]}, rec)
            self.assertEqual(rec["status"], expected)
        self.assertEqual(rec["failed"], {"1:1:1:de-DE": 3})

    def test_state_merge_and_cooldown(self):
        with tempfile.TemporaryDirectory() as d:
            st.save_merged(d, {"a": {"id": "a", "status": "partial", "checked_at": "1", "filled": 1}}, {})
            os.makedirs(d + "/w"), os.makedirs(d + "/cool")
            with open(d + "/w/0.jsonl", "w") as f:
                f.write(st.dump_lines([{"id": "a", "status": "done", "checked_at": "2", "filled": 5}, {"id": "b", "status": "done", "checked_at": "2"}]))
            st.write_json(d + "/cool/0.json", {"until": st.after(hours=2), "reason": "x"})
            shows, control = st.merge(d)
            self.assertEqual((shows["a"]["filled"], len(shows)), (5, 2))
            st.save_merged(d, shows, control)
            self.assertEqual(os.listdir(d + "/w") + os.listdir(d + "/cool"), [])
            with mock.patch.dict(os.environ, {"GITHUB_OUTPUT": d + "/out"}), mock.patch.object(ral.time, "sleep") as slept:
                ral.cmd_plan(mock.Mock(state=d, workers=2, only="", out=d + "/q"))
            self.assertIn("count=0", open(d + "/out").read())
            self.assertIn("again=true", open(d + "/out").read())   # cooldown longer than one wait: next run keeps waiting
            self.assertAlmostEqual(slept.call_args[0][0], 2 * 3600 + 5, delta=10)
            self.assertFalse(os.path.exists(d + "/q"))

    def test_config_keeps_arabic_show_text_out(self):
        self.assertEqual(json.load(open(ral.CONFIG))["skip_show_level"], ["ar-SA"])


if __name__ == "__main__":
    unittest.main()


class CooldownRestartAndDaily(unittest.TestCase):
    def test_plan_waits_for_a_cooldown_that_ends_soon(self):
        with tempfile.TemporaryDirectory() as d:
            st.write_json(d + "/control.json", {"cooldown_until": st.after(minutes=10), "cooldown_reason": "x"})
            clock = {"shift": 0}
            real = st.utcnow

            def sleep(sec):
                clock["shift"] = sec + 1

            with mock.patch.dict(os.environ, {"GITHUB_OUTPUT": d + "/out"}), \
                    mock.patch.object(ral.time, "sleep", side_effect=sleep), \
                    mock.patch.object(st, "utcnow", side_effect=lambda: real() + timedelta(seconds=clock["shift"])), \
                    mock.patch.object(ral, "build_queue", return_value=[]), \
                    mock.patch.object(ral, "crunchyroll_series", return_value={}), \
                    mock.patch.object(ral, "fresh_series", return_value=set()), \
                    mock.patch.object(ral, "popularity", return_value={}):
                ral.cmd_plan(mock.Mock(state=d, workers=2, only="", out=d + "/q"))
            out = open(d + "/out").read()
            self.assertNotIn("again=true", out)
            self.assertGreater(clock["shift"], 600)

    def test_finish_starts_the_next_run_during_a_cooldown(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(ral, "ROOT", d), \
                mock.patch.dict(os.environ, {"GITHUB_OUTPUT": d + "/out"}):
            st.write_json(d + "/s/control.json", {"cooldown_until": st.after(hours=1)})
            ral.cmd_finish(mock.Mock(state=d + "/s"))
            self.assertIn("again=true", open(d + "/out").read())

    def test_daily_totals_are_kept_and_counted_once(self):
        runs = [{"at": "2026-12-24T09:33:08+00:00", "saved": 6465},
                {"at": "2026-12-24T21:30:00+00:00", "saved": 10},      # 00:30 Riyadh on Dec 25
                {"at": "2026-12-25T10:00:00+00:00", "saved": 5}]
        c = {"runs": list(runs)}
        ral.update_daily(c)
        self.assertEqual(c["daily"], {"2026-12-24": 90797, "2026-12-25": 15})
        ral.update_daily(c)
        self.assertEqual(c["daily"], {"2026-12-24": 90797, "2026-12-25": 15})
        c["runs"] = runs[1:] + [{"at": "2026-12-26T05:00:00+00:00", "saved": 7}]
        ral.update_daily(c)
        self.assertEqual(c["daily"], {"2026-12-24": 90797, "2026-12-25": 15, "2026-12-26": 7})
        self.assertEqual(c["daily_counted"], sorted(r["at"] for r in c["runs"]))


class PartlyTranslatedTitles(unittest.TestCase):
    def test_chinese_with_many_latin_names(self):
        t = "Becky Lynch tries \u8a66\u5716\u6311\u64a5 The Judgment Day \u6210\u54e1\uff0c\u6700\u5f8c\u5728\u83ef\u76db\u9813\u7279\u5340\u8207 Roxanne Perez \u5c0d\u6c7a\u3002"
        self.assertTrue(langs.looks_like("zh-TW", t))
        self.assertFalse(langs.looks_like("zh-CN", "\u305d\u308c\u306f\u6050\u6016\u306e\u4e16\u754c\u3067\u3059\u3002"))

    def test_titles_only_partly_translated(self):
        en = {"a": ("Pilot", "English overview of the pilot episode here."),
              "b": ("The Queen's Battle: Part 1", "English overview of the second one here."),
              "c": ("The Queen's Battle: Part 2", "English overview of the third one here."),
              "d": ("Home", "English overview of the fourth one here.")}
        ru = {"a": ("Пилотный эпизод", en["a"][1]), "b": ("The Queen's Battle: 1 часть", en["b"][1]),
              "c": ("The Queen's Battle: 2 часть", en["c"][1]), "d": ("Home", en["d"][1])}
        hr = {"a": ("Pilot epizoda", en["a"][1]), "b": ("The Queen's Battle: 1. dio", en["b"][1]),
              "c": ("The Queen's Battle: 2. dio", en["c"][1]), "d": ("Home", en["d"][1])}
        ar = {"a": ("الحلقة التجريبية", "وصف عربي للحلقة الأولى هنا مكتوب بالعربية."), "b": en["b"], "c": en["c"], "d": en["d"]}
        texts, dropped = langs.genuine_texts({"xx-XX": ar, "en-US": en, "ar-SA": ar, "ru-RU": ru, "hr-HR": hr,
                                              "sk-SK": ar, "bg-BG": ar})
        self.assertEqual(texts["ru-RU"]["b"], ("The Queen's Battle: 1 часть", ""))
        self.assertIn("hr-HR", texts)
        self.assertNotIn("sk-SK", texts)
        self.assertNotIn("bg-BG", texts)


class VerifiedCrunchyrollOverrides(unittest.TestCase):
    APPROVED = {
        "G24H1NM7D": 44887, "G3KHEVDV7": 103159, "G5PHNM4WD": 66991, "G63K4W296": 60874,
        "G649MZM8Y": 35440, "G64PE3D0R": 23674, "G6GG38246": 26707, "G6KE59GE6": 42713,
        "G6VNQKMDR": 34149, "G79H23WQ7": 194625, "G79H23ZD5": 67111, "G8DHV78P3": 34113,
        "G8DHV7W21": 12609, "G9VHN9K0K": 43778, "GG5H5XQK4": 57775, "GMEHMENP7": 27117,
        "GQWH0GDKJ": 36157, "GQWH0M4NN": 259101, "GR19V7816": 62715, "GR759KK5Y": 34802,
        "GRDQE71GY": 38441, "GRGG7701R": 42511, "GRZJEQ3V6": 43167, "GRZXQ1Z4Y": 19752,
        "GT00194374": 45782, "GW4HM7NM3": 206047, "GY75KQN36": 44455, "GY8VX351Y": 37867,
        "GYGG2ZDEY": 306490, "GYKEHE5M1": 21210, "GYQ4M8016": 31709, "GYVNE7QD6": 46350,
        "GYWEQ4Q3Y": 61752, "GYWEQQD2Y": 20111, "GYX0JWZMR": 36287, "GZJH3D0K2": 44281,
    }
    NOT_APPROVED = ("G3KHEEE52", "G6X034P0Y", "GRJQVJNXY", "GRX031256", "GY7527GM6")

    def test_approved_shows_resolve_to_their_verified_tmdb_id(self):
        import build_all_crunchyroll_plans as cr
        overrides = json.load(open(cr.OVERRIDES))
        self.assertEqual(len(self.APPROVED), 36)
        for sid, tv in self.APPROVED.items():
            self.assertEqual(overrides.get(sid), tv, sid)
            with mock.patch.object(cr, "tm", side_effect=AssertionError("override must not search TMDB")):
                got, info = cr.match_show({"id": sid, "title": "x"}, overrides)
            self.assertEqual((got, info.get("method")), (tv, "override"), sid)
        for sid in self.NOT_APPROVED:
            self.assertNotIn(sid, overrides)


class OtherWorkersRateLimit(unittest.TestCase):
    def test_a_rate_limit_reported_by_another_worker_does_not_stop_this_worker(self):
        w = ral.Worker("3", {"shows": []}, 10)
        puts = []
        w.remote.put = lambda *a, **k: puts.append(a[0])
        w.remote.cooldown_reported = lambda: True   # another worker wrote cool/<k>.json
        w.records["netflix:1"] = {"id": "netflix:1", "status": "done"}
        w.saved_at = 0
        w.save()   # used to raise Stop("cooldown")
        self.assertEqual(puts, ["w/3.jsonl"])

    def test_the_report_of_one_worker_still_pauses_the_next_run(self):
        with tempfile.TemporaryDirectory() as d:
            st.write_json(d + "/control.json", {})
            os.makedirs(d + "/cool")
            st.write_json(d + "/cool/3.json", {"until": "2026-12-30T21:16:00+00:00", "reason": "TMDB rate limit"})
            shows, control = st.merge(d)
            self.assertEqual(control["cooldown_until"], "2026-12-30T21:16:00+00:00")
