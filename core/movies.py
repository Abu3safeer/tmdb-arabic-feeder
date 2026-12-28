"""Watcher-Data & Shahid-artwork-index movies: cleaning, strict TMDB matching, and gap calculation.

Everything here is a pure function; downloads and TMDB API calls live in build_watcher_movies.py.
Text is never machine-translated and existing TMDB fields are never overwritten.
"""
import re
from collections import Counter

from . import langs, watcher as wr

PLATFORMS = wr.PLATFORMS  # ("shahid", "netflix", "starzplay", "amazon", "tod")

MOVIE_LOCALES = {
    "ar": "ar-SA", "en": "en-US", "fr": "fr-FR", "id": "id-ID",
    "hi": "hi-IN", "ta": "ta-IN", "te": "te-IN",
    "cs": "cs-CZ", "da": "da-DK", "de": "de-DE", "el": "el-GR",
    "es-419": "es-MX", "es-ES": "es-ES", "fi": "fi-FI", "fil": "tl-PH",
    "he": "he-IL", "hu": "hu-HU", "it": "it-IT", "ja": "ja-JP",
    "ko": "ko-KR", "ms": "ms-MY", "nb": "no-NO", "nl": "nl-NL",
    "pl": "pl-PL", "pt-BR": "pt-BR", "pt-PT": "pt-PT", "ro": "ro-RO",
    "ru": "ru-RU", "sv": "sv-SE", "th": "th-TH", "tr": "tr-TR",
    "zh-CN": "zh-CN", "zh-TW": "zh-TW",
}

NON_LATIN_SCRIPT = {
    "ar": "\u0600-\u06ff\u0750-\u077f",
    "hi": "\u0900-\u097f",
    "ta": "\u0b80-\u0bff",
    "te": "\u0c00-\u0c7f",
    "el": "\u0370-\u03ff",
    "he": "\u0590-\u05ff",
    "ja": "\u3040-\u30ff\u4e00-\u9fff",
    "ko": "\uac00-\ud7af\u1100-\u11ff",
    "ru": "\u0400-\u04ff",
    "th": "\u0e00-\u0e7f",
    "zh-CN": "\u4e00-\u9fff",
    "zh-TW": "\u4e00-\u9fff",
}


def tmdb_locale(loc):
    """Map a Watcher-Data locale key to its TMDB language code, or None if unsupported."""
    return MOVIE_LOCALES.get(loc)


def _right_script(loc, text):
    chars = NON_LATIN_SCRIPT.get(loc)
    if not chars:
        return True
    need = 0.25 if loc in ("ja", "zh-CN", "zh-TW", "ko") else 0.5
    return wr.share(chars, text) >= need


def clean_movie_title(loc, text):
    """Return a clean movie title for loc, or '' if placeholder/promo/wrong-script."""
    t = langs.clean(text)
    if not t or len(t) > 200:
        return ""
    if wr.CLIP.match(t) or wr.CODE.match(t) or wr.SEASON_NAME.match(t):
        return ""
    if wr.PROMO.match(t) or wr.PROMO_ANY.search(t):
        return ""
    if loc == "ar" and wr.SPELLED.search(t):
        return ""
    if not _right_script(loc, t):
        return ""
    return t


def clean_movie_overview(loc, text, ttl=""):
    """Return a clean movie overview for loc, or '' if promo/too-short/wrong-language."""
    o = langs.clean(text)
    if not o or len(o) < 15:
        return ""
    if wr.PROMO.match(o) or wr.PROMO_ANY.search(o):
        return ""
    if ttl and wr.norm(o) == wr.norm(ttl):
        return ""
    if not _right_script(loc, o):
        return ""
    code = tmdb_locale(loc)
    if not code:
        return ""
    if loc != "ar" and len(o) >= 30 and not langs.looks_like(code, o):
        return ""
    return o


def clean_movie_work(work):
    """Clean all locale titles and overviews of a raw platform movie work.
    Returns ({tmdb_code: (title, overview)}, Counter(dropped_reasons)).
    Never machine-translates; drops untranslated English echoes in foreign locales."""
    raw_titles = work.get("titles") or {}
    raw_descs = work.get("descriptions") or {}
    en_title_norm = wr.norm(raw_titles.get("en") or "")
    en_desc_norm = wr.norm(raw_descs.get("en") or "")

    out, dropped = {}, Counter()
    locs = sorted(
        set(raw_titles) | set(raw_descs),
        key=lambda x: (0 if x == "ar" else 1 if x == "en" else 2, x),
    )
    for loc in locs:
        code = tmdb_locale(loc)
        if not code:
            continue
        rt = raw_titles.get(loc) or ""
        rd = raw_descs.get(loc) or ""
        t = clean_movie_title(loc, rt)
        if rt and not t:
            dropped["title:%s" % loc] += 1
        o = clean_movie_overview(loc, rd, t)
        if rd and not o:
            dropped["overview:%s" % loc] += 1

        if loc != "en":
            if o and en_desc_norm and wr.norm(o) == en_desc_norm:
                o = ""
                dropped["echo_en_overview:%s" % loc] += 1
            if t and en_title_norm and wr.norm(t) == en_title_norm:
                t = ""
                dropped["echo_en_title:%s" % loc] += 1

        if t or o:
            prev_t, prev_o = out.get(code, ("", ""))
            out[code] = (prev_t or t, prev_o or o)
    return out, dropped


# ------------------------------------------------------------------ strict matching
def movie_identity(work, tm):
    """Does TMDB movie 'tm' genuinely match platform movie 'work'?
    Returns (ok: bool, score: float, note: str).

    work: {titles: {loc: str}, descriptions: {loc: str}, year: int|None,
           runtime: int|None (minutes), cast: [str], directors: [str],
           arabic: bool|None, imdb_hints: set[str]}
    tm:   {id: int, titles: [str], year: int|None, runtime: int|None,
           language: str, cast: [str], directors: [str], overviews: {loc: str},
           imdb_id: str|None, popularity: float}
    """
    w_titles = [t for t in (work.get("titles") or {}).values() if t]
    t_titles = [t for t in (tm.get("titles") or []) if t]
    if not w_titles or not t_titles:
        return False, 0.0, "no titles"

    best = max((wr.ratio(a, b) for a in w_titles for b in t_titles), default=0.0)
    w_comp = {wr.comparable(t) for t in w_titles if wr.comparable(t)}
    t_comp = {wr.comparable(t) for t in t_titles if wr.comparable(t)}
    exact = bool(w_comp & t_comp)

    wy, ty = work.get("year"), tm.get("year")
    year_diff = abs(wy - ty) if (wy and ty) else None
    if year_diff is not None and year_diff > 3:
        return False, 0.0, "year %s vs %s" % (wy, ty)

    cast = wr.people_hits(work.get("cast") or [], tm.get("cast") or [])
    can_cast = min(len(wr._people(work.get("cast") or [])), len(wr._people(tm.get("cast") or [])))
    crew = wr.people_hits(work.get("directors") or [], tm.get("directors") or [])
    people = cast >= 1 or crew >= 1

    wr_min, tr_min = work.get("runtime"), tm.get("runtime")
    rt_diff = abs(wr_min - tr_min) if (wr_min and tr_min and wr_min >= 20 and tr_min >= 20) else None
    rt_close = rt_diff is not None and rt_diff <= 15
    rt_far = rt_diff is not None and rt_diff > 45

    ov = 0.0
    w_descs = work.get("descriptions") or {}
    t_ovs = tm.get("overviews") or {}
    for loc in ("ar", "en", "fr"):
        if w_descs.get(loc) and t_ovs.get(loc):
            ov = max(ov, wr.ratio(w_descs[loc][:240], t_ovs[loc][:240]))

    imdb_hints = work.get("imdb_hints") or ()
    imdb_match = bool(tm.get("imdb_id") and tm["imdb_id"] in imdb_hints)

    score = (
        best * 40.0
        + (20.0 if exact else 0.0)
        + min(cast, 5) * 14.0
        + min(crew, 2) * 18.0
        + (25.0 if imdb_match else 0.0)
        + (12.0 if year_diff == 0 else 6.0 if year_diff == 1 else 0.0)
        + (8.0 if rt_close else 0.0)
        + (15.0 if ov >= 0.6 else 0.0)
    )
    note = "name %.2f%s, yr %s/%s, cast %d/%d, dir %d, rt %s/%s, ov %.2f%s" % (
        best, " exact" if exact else "", wy, ty, cast, can_cast, crew, wr_min, tr_min, ov,
        ", imdb" if imdb_match else "",
    )

    # Contradiction guards (always reject mismatches)
    if can_cast >= 4 and cast == 0 and crew == 0 and ov < 0.65 and not (imdb_match and exact and (year_diff is None or year_diff <= 1)):
        return False, score, "other cast: " + note
    if work.get("arabic") is not None and work["arabic"] != (tm.get("language") == "ar"):
        if not (cast >= 2 or crew >= 1 or (imdb_match and exact)):
            return False, score, "other original language: " + note
    if rt_far and not (cast >= 2 or crew >= 1):
        return False, score, "runtime mismatch: " + note

    near_year = year_diff is not None and year_diff <= 1
    close_year = year_diff is not None and year_diff <= 2

    # 1. Verified elCinema IMDb hint (MUST still agree on title AND year or people)
    if imdb_match and (exact or best >= 0.72) and (close_year or people or ov >= 0.55):
        return True, score, note

    # 2. Exact title + strong corroboration
    if exact and near_year and (people or ov >= 0.55 or (rt_close and can_cast < 4)):
        return True, score, note
    if exact and year_diff == 0 and can_cast < 2 and not rt_far:
        return True, score, note
    if exact and (cast >= 2 or crew >= 1) and (year_diff is None or close_year):
        return True, score, note

    # 3. High title similarity + people/overview proof
    if best >= 0.85 and (cast >= 2 or (crew >= 1 and near_year) or (cast >= 1 and near_year and rt_close) or (ov >= 0.72 and near_year)):
        return True, score, note

    # 4. Different localized title, proven by strong cast + year
    if cast >= 3 and near_year and best >= 0.45 and not rt_far:
        return True, score, note

    return False, score, "not confirmed: " + note


def pick_movie_candidate(work, candidates):
    """Evaluate TMDB candidates strictly. Returns (best_tm | None, status, note).
    status is 'matched', 'ambiguous', or 'unmatched'."""
    passed, failed = [], []
    for tm in candidates:
        ok, score, note = movie_identity(work, tm)
        if ok:
            passed.append((score, tm, note))
        else:
            failed.append((score, tm, note))
    if not passed:
        best_fail = max(failed, key=lambda x: x[0])[2] if failed else "no candidates"
        return None, "unmatched", best_fail
    passed.sort(key=lambda x: (x[0], x[1].get("popularity") or 0.0), reverse=True)
    if len(passed) >= 2:
        gap = passed[0][0] - passed[1][0]
        if gap < 20.0 and "imdb" not in passed[0][2]:
            return None, "ambiguous", "close candidates %s vs %s (%.1f vs %.1f)" % (
                passed[0][1]["id"], passed[1][1]["id"], passed[0][0], passed[1][0])
    return passed[0][1], "matched", passed[0][2]


# ------------------------------------------------------------------ TMDB movie gaps
def movie_translations_index(payload):
    """Index TMDB /movie/{id}/translations as {code: (title, overview)}."""
    out = {}
    for t in (payload or {}).get("translations") or []:
        d = t.get("data") or {}
        out["%s-%s" % (t.get("iso_639_1"), t.get("iso_3166_1"))] = (
            (d.get("title") or "").strip(),
            (d.get("overview") or "").strip(),
        )
    return out


def movie_empty_fields(index, code, title, overview):
    """Only fields with no text at all on TMDB. Existing TMDB text is never overwritten."""
    have = [index.get(c, ("", "")) for c in (code,) + langs.ALIASES.get(code, ())]
    out = {}
    if title and not any(h[0] for h in have):
        out["title"] = title
    if overview and not any(h[1] for h in have):
        out["overview"] = overview
    return out


def movie_missing_items(movie, translations_payload, texts):
    """Compute exact missing TMDB movie translation plans from live /movie/{id}/translations.
    Returns {tmdb_code: [plan_item]} with ar-SA prioritized first."""
    movie_id = movie["id"]
    orig_lang = movie.get("original_language") or ""
    index = movie_translations_index(translations_payload)
    out = {}
    ordered_codes = sorted(texts.keys(), key=lambda c: (0 if c == "ar-SA" else 1, c))
    for code in ordered_codes:
        pair = texts[code]
        title, ov = (pair[0] or ""), (pair[1] or "")
        if langs.base(code) == orig_lang:
            title = ""  # TMDB leaves original-language translation title blank
        f = movie_empty_fields(index, code, title, ov)
        if f:
            out[code] = [{
                "key": "movie:%s:%s" % (movie_id, code),
                "s": 0,
                "n": 0,
                "movie": True,
                "fields": f,
                "src": "movie",
            }]
    return out


# ------------------------------------------------------------------ merge across platforms
def merge_movies(parts):
    """Merge matched platform texts for one TMDB movie in PLATFORMS priority order.
    Each part: {platform, id, texts: {tmdb_code: (title, overview)}}.
    Returns {tmdb_code: [title, overview]} with ar-SA first."""
    by_plat = sorted(parts, key=lambda p: PLATFORMS.index(p["platform"]) if p["platform"] in PLATFORMS else 99)
    merged = {}
    for p in by_plat:
        for code, (t, o) in (p.get("texts") or {}).items():
            cur_t, cur_o = merged.get(code, ("", ""))
            merged[code] = (cur_t or t or "", cur_o or o or "")
    ordered = {}
    for code in sorted(merged.keys(), key=lambda c: (0 if c == "ar-SA" else 1, c)):
        t, o = merged[code]
        if t or o:
            ordered[code] = [t, o]
    return ordered
