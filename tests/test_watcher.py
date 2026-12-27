import json
import os
import tempfile
import unittest
from unittest import mock

import build_watcher_text as bw
import run_all_languages as ral
from core import mlstate as st, watcher as wr


def episodes(count, first=1, titles=None, descriptions=None, prefix="e"):
    return [{"id": "%s%d" % (prefix, n), "n": n, "date": "", "titles": (titles or {}).get(n, {}), "descriptions": (descriptions or {}).get(n, {})}
            for n in range(first, first + count)]


def work(seasons, platform="shahid", wid="1", **kw):
    w = {"platform": platform, "id": wid, "titles": {"en": "Resurrection: Ertugrul", "ar": "قيامة أرطغرل"}, "descriptions": {},
         "seasons": [{"id": "s%d" % n, "number": n, "episodes": e, "year": None, "descriptions": {}} for n, e in seasons],
         "years": {2014}, "arabic": None, "cast": ["Engin Altan Düzyatan", "Esra Bilgiç"], "directors": []}
    w.update(kw)
    return w


def tmdb_show(seasons, **kw):
    s = {"id": 64000, "name": "Resurrection: Ertugrul", "names": ["Resurrection: Ertugrul", "Diriliş: Ertuğrul"], "first": "2014-12-10", "language": "tr",
         "popularity": 9, "cast": ["Engin Altan Düzyatan", "Esra Bilgiç"], "crew": [], "overview": {"en": "", "ar": ""}, "translations": {}, "groups": [],
         "seasons": {n: [{"n": i, "name": (names or {}).get(i, "Episode %d" % i), "date": ""} for i in range(1, c + 1)] for n, c, names in seasons}}
    s.update(kw)
    return s


class Numbering(unittest.TestCase):
    def test_split_episodes_are_held(self):
        ready, held = wr.check_seasons(work([(1, episodes(76))]), tmdb_show([(1, 26, None), (2, 35, None)]))
        self.assertEqual(ready, {})
        self.assertEqual((held[0]["reason"], held[0]["platform_episodes"], held[0]["tmdb_episodes"]), ("episode_count", 76, 26))

    def test_same_numbers_are_ready(self):
        ready, held = wr.check_seasons(work([(1, episodes(26)), (2, episodes(35))]), tmdb_show([(1, 26, None), (2, 35, None)]))
        self.assertEqual(([len(v) for v in ready.values()], held), ([26, 35], []))
        self.assertEqual(ready[2][0], ("e1", 1))

    def test_season_after_a_different_one_is_held(self):
        ready, held = wr.check_seasons(work([(1, episodes(76)), (2, episodes(35))]), tmdb_show([(1, 26, None), (2, 35, None)]))
        self.assertEqual((ready, [h["reason"] for h in held]), ({}, ["episode_count", "earlier_season_differs"]))

    def test_same_count_with_other_numbers(self):
        self.assertEqual(wr.check_seasons(work([(1, episodes(10, first=5))]), tmdb_show([(1, 10, None)]))[1][0]["reason"], "numbers_differ")

    def test_incomplete_double_and_unknown_seasons(self):
        tm = tmdb_show([(1, 10, None)])
        self.assertEqual(wr.check_seasons(work([(1, episodes(6))]), tm)[1][0]["reason"], "fewer_on_platform")
        self.assertEqual(wr.check_seasons(work([(1, episodes(9) + episodes(1))]), tm)[1][0]["reason"], "duplicate_numbers")
        self.assertEqual(wr.check_seasons(work([(2, episodes(10))]), tm)[1][0]["reason"], "season_not_on_tmdb")
        self.assertEqual({h["reason"] for h in wr.check_seasons(work([(1, episodes(10)), (1, episodes(10))]), tm)[1]}, {"duplicate_season"})

    def test_missing_episode_number_is_never_guessed(self):
        eps = episodes(10)
        eps[3]["n"] = None
        self.assertEqual(wr.check_seasons(work([(1, eps)]), tmdb_show([(1, 10, None)]))[0], {})

    def test_other_order_shows_in_the_titles(self):
        names = {1: "The Storm", 2: "A Long Winter", 3: "Homecoming", 4: "The Traitor"}
        turned = {n: {"en": names[5 - n]} for n in names}
        ready, held = wr.check_seasons(work([(1, episodes(4, titles=turned))]), tmdb_show([(1, 4, names)]))
        self.assertEqual((ready, held[0]["reason"]), ({}, "titles_disagree"))

    def test_second_season_alone_needs_proof(self):
        names = {1: "The Storm", 2: "A Long Winter", 3: "Homecoming", 4: "The Traitor"}
        tm = tmdb_show([(1, 4, None), (2, 4, names)])
        self.assertEqual(wr.check_seasons(work([(2, episodes(4))]), tm)[1][0]["reason"], "season_not_confirmed")
        self.assertEqual(list(wr.check_seasons(work([(2, episodes(4, titles={n: {"en": t} for n, t in names.items()}))]), tm)[0]), [2])

    def test_renumbered_on_tmdb_after_the_check(self):
        payload = {"counts": {"1": 2, "2": 2}, "pairs": [["1:1", 1, 1], ["2:1", 2, 1]]}
        self.assertEqual(wr.still_same(payload, {1: [1, 2], 2: [1, 2, 3]}), ([("1:1", 1, 1)], [2]))


class SameShow(unittest.TestCase):
    def test_title_with_cast(self):
        self.assertTrue(wr.identity(work([(1, episodes(76))]), tmdb_show([(1, 26, None)]))[0])

    def test_same_title_other_cast_or_language(self):
        w = work([(1, episodes(26))], cast=["Tom Hanks", "Meg Ryan", "Bill Murray", "Uma Thurman"])
        tm = tmdb_show([(1, 26, None)], cast=["Ali Hassan", "Omar Said", "Laila Fouad", "Nour Sami"])
        self.assertFalse(wr.identity(w, tm)[0])
        self.assertFalse(wr.identity(work([(1, episodes(26))], arabic=True, cast=[]), tmdb_show([(1, 26, None)]))[0])

    def test_title_alone_is_not_enough(self):
        self.assertFalse(wr.identity(work([(1, episodes(30))], cast=[]), tmdb_show([(1, 26, None)]))[0])

    def test_equal_candidates_are_left_alone(self):
        a, b = tmdb_show([(1, 26, None)]), tmdb_show([(1, 26, None)], id=2)
        tm = mock.Mock()
        tm.search.return_value = [{"id": i, "names": a["names"], "first": "2014-12-10"} for i in (64000, 2)]
        tm.structure.side_effect = lambda i: a if i == 64000 else b
        show, why = bw.find(tm, work([(1, episodes(26))]))
        self.assertIsNone(show)
        self.assertIn("ambiguous", why)


class Noise(unittest.TestCase):
    def test_generic_titles(self):
        for loc, t in (("en", "Episode 1"), ("en", "S1 | E1"), ("en", "S1 E1"), ("en", "Landman S1 | E1"), ("en", "Tik Tak | Ep 92"), ("en", "24"),
                       ("en", "EP22"), ("ar", "الحلقة 1"), ("ar", "الحلقة ١٢"), ("ar", "حلقة #13"), ("ar", "المسار | الحلقة 30"), ("ar", "حروف و رسوم | الحلقه 1"),
                       ("ar", "الحلقة الأخيرة"), ("ar", "الحلقة الثانية عشرة"), ("ar", "The Last Fight"), ("ar", "ذا سترو كوليكشن آند ذا روبودنكر"), ("en", "محاكمة")):
            self.assertEqual(wr.title(loc, t), "", t)
        self.assertEqual(wr.title("ar", "قيامة أرطغرل 5", ["قيامة أرطغرل"]), "")
        self.assertEqual(wr.title("en", "THE IDOLM@STER.KR EP22", ["THE IDOLM@STER.KR"]), "")

    def test_real_titles_stay(self):
        for loc, t, want in (("en", "The Ivy | E11  Truth", "Truth"), ("en", "Hourouf Wa Rousoum S6 | E1 Sheep", "Sheep"), ("ar", "محاكمة سقراط", "محاكمة سقراط"),
                             ("en", "Supernatural: Season 4 Episode 4 Metamorphosis", "Metamorphosis"), ("en", "EPISODE 6 - TRAPPED", "TRAPPED"),
                             ("ar", "الحلقة 9  منطقة المليحة وقصر الحصن", "منطقة المليحة وقصر الحصن")):
            self.assertEqual(wr.title(loc, t), want)

    def test_promotion_is_not_a_description(self):
        for loc, t in (("ar", 'شاهد "حب بلا حدود" الحلقة 12 مترجمة كاملة'), ("ar", "تابعوا أحداث الحلقة الجديدة من المسلسل"), ("ar", "أحداث مشوقة وحصرية على منصة TOD."),
                       ("en", "Watch the latest episode of the series now"), ("en", "Catch up with all the highlights of day two"), ("ar", "A village is being terrorized by a ghoul.")):
            self.assertEqual(wr.overview(loc, t), "", t)
        good = "يكتشف خليل سر عودة والده بعد عشرين عاماً من الغياب."
        self.assertEqual(wr.overview("ar", good), good)
        self.assertEqual(wr.overview("ar", "الحلقة الأخيرة: " + good), good)

    def test_repeats_and_copies_are_dropped(self):
        story = "يتنافس المشاركون في مسابقة القرآن الكريم أمام لجنة التحكيم."
        own = "تصل عليا إلى لبنان مع نعش زوجها فتتغير حياة العائلة كلها."
        about = "تدور أحداث المسلسل حول قبيلة تبحث عن موطن جديد لها."
        d = {1: {"ar": story + " 1"}, 2: {"ar": story + " 2"}, 3: {"ar": own}, 4: {"ar": about}}
        texts = wr.clean_work(work([(1, episodes(4, descriptions=d))], descriptions={"ar": about}))["ar-SA"]
        self.assertEqual({k: v[1] for k, v in texts.items()}, {"e3": own, "show": about})

    def test_english_answer_is_not_a_translation(self):
        en = "A village within the domain is being terrorized by a ghoul that dwells in a lake."
        texts = wr.clean_work(work([(1, episodes(1, descriptions={1: {"en": en, "fr": en, "ar": en}}))], titles={"en": "Dororo"}))
        self.assertEqual({loc for loc, x in texts.items() if "e1" in x}, {"en-US"})


class Merge(unittest.TestCase):
    def part(self, platform, texts, ready, **kw):
        return dict({"platform": platform, "work": "1", "tv": 5, "name": "X", "ready": ready, "counts": {s: len(r) for s, r in ready.items()}, "texts": texts}, **kw)

    def test_platforms_complete_each_other(self):
        a = self.part("tod", {"ar-SA": {"t1": ("عنوان تود", "وصف تود"), "t9": ("معلّق", "")}, "en-US": {"t1": ("T", "")}}, {"1": [["t1", 1]]})
        b = self.part("shahid", {"ar-SA": {"s1": ("عنوان شاهد", "")}}, {"1": [["s1", 1]]})
        p = wr.merge_shows([a, b])[5]
        self.assertEqual(p["texts"], {"ar-SA": {"1:1": ("عنوان شاهد", "وصف تود")}, "en-US": {"1:1": ("T", "")}})
        self.assertEqual((p["pairs"], p["counts"], p["platforms"]), ([["1:1", 1, 1]], {"1": 1}, ["shahid", "tod"]))

    def test_held_seasons_never_reach_the_payload(self):
        p = self.part("tod", {"ar-SA": {"show": ("اسم", ""), "t1": ("عنوان", "")}}, {})
        self.assertEqual((wr.merge_shows([p])[5]["pairs"], wr.merge_shows([p])[5]["texts"]), ([], {"ar-SA": {"show": ("اسم", "")}}))


class Queue(unittest.TestCase):
    INDEX = {"5": {"digest": "a", "popularity": 3, "missing": {"ar-SA": [1, 0]}}, "6": {"digest": "b", "popularity": 9, "missing": None},
             "7": {"digest": "c", "popularity": 99, "missing": {}}}

    def ids(self, shows=None, busy=()):
        return [q["id"] for q in ral.watcher_queue(self.INDEX, shows or {}, "2026-01-02", busy)]

    def test_due_shows(self):
        self.assertEqual(self.ids(), ["watcher:6", "watcher:5"])
        self.assertEqual(self.ids(busy={6}), ["watcher:5"])
        self.assertEqual(self.ids({"watcher:5": {"digest": "a", "status": "done", "next_check": "2026-02"}}), ["watcher:6"])
        self.assertEqual(self.ids({"watcher:5": {"digest": "old", "status": "done", "next_check": "2026-02"}}), ["watcher:6", "watcher:5"])
        self.assertEqual(self.ids({"watcher:5": {"digest": "a", "status": "partial"}}), ["watcher:5", "watcher:6"])

    def test_older_sources_keep_their_turn(self):
        self.assertEqual(ral.mix([1, 2], "abcdef"), [1, "a", "b", 2, "c", "d", "e", "f"])
        self.assertEqual(ral.mix([1, 2, 3], []), [1, 2, 3])

    def worker(self, crunchyroll=None):
        w = ral.Worker(0, {"shows": [], "config": {"skip_show_level": ["ar-SA"]}, "crunchyroll_tv": crunchyroll or {}}, 60)
        payload = {"tv": 5, "counts": {"1": 2, "2": 1}, "pairs": [["1:1", 1, 1], ["2:1", 2, 1]],
                   "texts": {"ar-SA": {"1:1": ["عنوان", "وصف الحلقة الأولى"], "2:1": ["آخر", ""], "show": ["", "وصف المسلسل"]}}}
        w.remote = mock.Mock(watcher_text=mock.Mock(return_value=payload))
        written = {}
        w.write = lambda tv, todo, rec: written.update(todo)
        return w, written

    def visit(self, w):
        eps = [{"season_number": s, "episode_number": n} for s, n in ((1, 1), (1, 2), (2, 1), (2, 2))]  # TMDB added an episode to season 2
        api = mock.Mock()
        api.episode_translations.return_value = {"translations": [{"iso_639_1": "ar", "iso_3166_1": "SA", "data": {"name": "موجود", "overview": ""}}]}
        api.tv_translations.return_value = {}
        item = {"id": "watcher:5", "source": "watcher", "sid": "5", "info": {"tv": 5, "digest": "a"}, "rec": {}}
        with mock.patch.object(ral, "tmdb", lambda: api), mock.patch.object(ral, "tmdb_regular_episodes", lambda t, tv: ({"id": 5, "name": "X"}, eps)):
            return w.show(item)

    def test_worker_fills_only_empty_fields_of_seasons_that_still_match(self):
        w, written = self.worker()
        rec = self.visit(w)
        self.assertEqual({p["key"]: p["fields"] for p in written["ar-SA"]},
                         {"5:show:ar-SA": {"overview": "وصف المسلسل"}, "5:1:1:ar-SA": {"overview": "وصف الحلقة الأولى"}})
        self.assertEqual((rec["digest"], rec["match"]["renumbered_since"]), ("a", [2]))

    def test_new_netflix_show_uses_only_verified_seasons(self):
        import build_netflix_plans as nfp
        w, _ = self.worker()
        w._nf = mock.Mock(**{"show.return_value": {"seasons": [{"video_id": i, "episodes": [1]} for i in (11, 12)]}})
        w.pool.shutdown()
        found = {"tv_id": 5, "tv": {"id": 5}, "pairs": [({"netflix_id": i, "nf_season": a, "nf_episode": b}, {"s": s, "n": n})
                                                        for i, a, b, s, n in ((1, 1, 1, 1, 1), (2, 1, 2, 1, 3), (3, 2, 1, 2, 1))]}
        info = {"show_id": "9", "name_en": "X", "wikidata_tmdb_tv": [5], "season_ids": ["11", "12"], "only_seasons": [1]}
        item = {"id": "netflix:9", "source": "netflix", "sid": "9", "info": info, "rec": {}}
        with mock.patch.object(nfp, "resolve_show", return_value=(found, [])), mock.patch.object(nfp, "flatten"), \
                mock.patch.object(ral.ml, "read_netflix", return_value=(None, {})):
            self.assertEqual(w.read(item)[1], [(1, 1, 1)])
            found["tv_id"] = 6
            self.assertEqual(w.read(item)[1], "unmatched")

    def test_crunchyroll_goes_first(self):
        w, written = self.worker({"5": "waiting"})
        self.assertEqual((self.visit(w)["status"], written), ("waiting", {}))


class Build(unittest.TestCase):
    def test_from_files_to_payload(self):
        story = {n: "يخوض أرطغرل المعركة رقم %s ضد الأعداء ويحمي قبيلته." % w for n, w in ((1, "الأولى"), (2, "الثانية"), (3, "الثالثة"))}
        rows, full = [], []
        for wid, count in (("ok", 2), ("split", 3)):
            rows.append({"workId": wid, "level": "work", "titles": {"ar": "قيامة أرطغرل", "en": wid}, "descriptions": {}})
            rows += [{"workId": wid, "level": "episode", "episodeId": wid + str(n), "titles": {"ar": "الحلقة %d" % n}, "descriptions": {"ar": story[n]}} for n in range(1, count + 1)]
            full.append({"id": wid, "type": "SERIES", "year": 2014, "seasons": [{"id": "s", "number": "1", "episodes": [{"id": wid + str(n), "n": n} for n in range(1, count + 1)]}]})
        with tempfile.TemporaryDirectory() as d:
            paths = (os.path.join(d, "t"), os.path.join(d, "f"))
            for path, data in zip(paths, (rows, full)):
                with open(path, "w", encoding="utf-8") as f:
                    f.write("".join(json.dumps(dict({"seasonId": None, "episodeId": None}, **r)) + "\n" for r in data))
            tm = {"ok": tmdb_show([(1, 2, None)], id=1), "split": tmdb_show([(1, 2, None)], id=2)}
            reader = mock.Mock(calls=0)
            reader.filled.return_value = {(1, 1): [False, True]}
            args = mock.Mock(folder=d, work=d, state="", cache="", minutes=5, threads=2, limit=0, platforms=["tod"], if_changed=False)
            with mock.patch.object(bw, "download", lambda w: ("v1", {p: paths for p in wr.PLATFORMS})), mock.patch.object(bw, "Reader", lambda c: reader), \
                    mock.patch.object(bw, "find", lambda t, w, h=(): (tm[w["id"]], "test")):
                totals = bw.build(args)
                args.if_changed = True
                self.assertIsNone(bw.build(args))  # the same version is not prepared twice
            index, pending = st.read_json(os.path.join(d, "index.json"), {}), st.read_json(os.path.join(d, "pending_mismatches.json"), [])
            self.assertEqual([(p["work"], p["status"], p["reason"], p["fields_held"]) for p in pending], [("split", "episode_mismatch", "episode_count", {"ar-SA": 3})])
            self.assertEqual(index["shows"]["1"]["missing"], {"ar-SA": [1, 1]})  # the show's title and one overview
            self.assertEqual(index["shows"]["2"]["episodes"], 0)
            self.assertEqual(totals["to_feed"], 2)
            self.assertEqual(sorted(os.listdir(os.path.join(d, "wt"))), ["1.json.gz", "2.json.gz"])


if __name__ == "__main__":
    unittest.main()
