"""All-language feeder: what does the source have for one show, and what is missing on TMDB?

Flow for one show (source text is read fresh and never stored in the repository):
  read_crunchyroll / read_netflix -> every locale the source answers with its own text
  map                             -> source episode = TMDB episode (only verified pairs)
  missing_items                   -> fields that are empty on TMDB right now, per language
Existing TMDB text is never part of the result. A language without source text is left alone.
"""
import logging
from concurrent.futures import ThreadPoolExecutor
from difflib import SequenceMatcher

from . import langs, matching
from .planner import title_similarity, verify, _norm_title

log = logging.getLogger("sync")
SHOW = "show"  # item id of the show's own title / overview


# ------------------------------------------------------------------ sources
def locales_for(source, extra=()):
    known = langs.CRUNCHYROLL_LOCALES if source == "crunchyroll" else langs.NETFLIX_LOCALES
    return known + [x for x in extra or () if x not in known]


def _wrong_country(raw):
    """English must look like English: protects against a source that ignores the requested locale."""
    sample = "\n".join(o for _, o in list((raw.get(langs.EN) or {}).values())[:12] if o)
    return bool(sample) and len(sample) > 120 and not langs.looks_like(langs.EN, sample)


def read_crunchyroll(pool, sid, extra=()):
    """Returns (episodes in English with air dates, {locale: {id: (title, overview)}})."""
    import build_all_crunchyroll_plans as cr
    seasons = cr.cr_seasons(sid)

    def one(loc):
        eps = cr.cr_episodes(sid, seasons, loc)
        show = (cr.cr().get("/content/v2/cms/series/%s" % sid, locale=loc).get("data") or [{}])[0]
        items = {e["cr_id"]: (e["title"], e["description"]) for e in eps}
        items[SHOW] = (show.get("title") or "", show.get("description") or "")
        return loc, eps, items

    eps_en, raw = [], {}
    for loc, eps, items in pool.map(one, [langs.DEFAULT] + locales_for("crunchyroll", extra)):
        raw[loc] = items
        if loc == langs.EN:
            eps_en = eps
    if _wrong_country(raw):
        raise RuntimeError("Crunchyroll did not answer in the requested language")
    return eps_en, raw


def read_netflix(pool, src, sid, extra=(), nf=None):
    """Returns (netflix show in English | None, {locale: {id: (title, overview)}})."""
    c = src.client
    nf = nf or src.show(sid)
    if not nf or not nf.get("seasons"):
        return None, {}
    locs = [langs.DEFAULT] + locales_for("netflix", extra)
    jobs = [(loc, s["video_id"]) for loc in locs for s in nf["seasons"]] + [(loc, None) for loc in locs]

    def one(job):
        loc, season = job
        if season is None:
            return loc, {SHOW: c.show_text(sid, loc)}
        return loc, {e.get("videoId"): c.episode_text(e) for e in c.season_episodes(season, loc)}

    raw = {}
    for loc, items in pool.map(one, jobs):
        raw.setdefault(loc, {}).update(items)
    if _wrong_country(raw):
        raise RuntimeError("Netflix did not answer in the requested language")
    return nf, raw


# ------------------------------------------------------------------ mapping
def _better_title_elsewhere(title_en, te, tm_eps, sim):
    a = _norm_title(title_en)
    for o in tm_eps:
        if o is te:
            continue
        m = SequenceMatcher(None, a, _norm_title(o.get("name")))
        limit = max(0.8, sim + 0.05)
        if m.real_quick_ratio() < limit or m.quick_ratio() < limit:
            continue
        s2 = title_similarity(title_en, o.get("name"))
        if s2 is not None and s2 >= 0.8 and s2 > sim + 0.05:
            return True
    return False


def map_crunchyroll(eps_en, tm_eps):
    """[(source id, season, episode)] for verified pairs only, plus counts of what was left out."""
    regular = [e for e in eps_en if not matching.is_special(e)]
    regular.sort(key=lambda e: (e.get("air_date") or "", e.get("season_number") or 0, e.get("episode_number") or 0))
    ordered = sorted(tm_eps, key=lambda x: (x.get("season_number") or 0, x.get("episode_number") or 0))
    absolute = {(x.get("season_number"), x.get("episode_number")): i + 1 for i, x in enumerate(ordered)}
    found, stats = {}, {"specials": len(eps_en) - len(regular), "unmatched": 0, "unsure": 0}
    for e in regular:
        method, te = matching.match_episode(tm_eps, e.get("season_number"), e.get("episode_number"), e.get("air_date"), 2)
        if not method:
            stats["unmatched"] += 1
            continue
        src = dict(e, title_en=e.get("title") or "")
        verdict, _ = verify(src, te, method)
        key = (te["season_number"], te["episode_number"])
        same_num = te.get("episode_number") == e.get("episode_number")
        sim = title_similarity(src["title_en"], te.get("name"))
        if verdict != "verified":
            sure = False
        elif sim is not None:
            sure = (same_num or sim >= 0.85) and not _better_title_elsewhere(src["title_en"], te, tm_eps, sim)
        else:
            sure = same_num or absolute.get(key) == e.get("episode_number")
        found.setdefault(key, []).append((e["cr_id"], sure))
    pairs = []
    for (s, n), hits in found.items():
        if len(hits) == 1 and hits[0][1]:
            pairs.append((hits[0][0], s, n))
        else:
            stats["unsure"] += len(hits)  # not confirmed, or two source episodes claim one TMDB episode
    return sorted(pairs, key=lambda p: (p[1], p[2])), stats


# ------------------------------------------------------------------ TMDB
def translations_index(payload):
    out = {}
    for t in (payload or {}).get("translations") or []:
        d = t.get("data") or {}
        out["%s-%s" % (t.get("iso_639_1"), t.get("iso_3166_1"))] = (
            (d.get("name") or "").strip(), (d.get("overview") or "").strip())
    return out


def empty_fields(index, code, title, overview):
    """Only fields with no text at all on TMDB. Whatever is there stays, even if it looks weak."""
    have = [index.get(c, ("", "")) for c in (code,) + langs.ALIASES.get(code, ())]
    out = {}
    if title and not any(h[0] for h in have):
        out["name"] = title
    if overview and not any(h[1] for h in have):
        out["overview"] = overview
    return out


def missing_items(tmdb, tv, pairs, texts, skip_show=("ar-SA",), workers=6):
    """texts = genuine_texts() result. Returns ({tmdb language: [plan item]}, episodes checked)."""
    tv_id = tv["id"]

    def existing(p):
        return p, translations_index(tmdb().episode_translations(tv_id, p[1], p[2]))

    with ThreadPoolExecutor(workers) as ex:
        ep_index = list(ex.map(existing, pairs))
    show_index = translations_index(tmdb().tv_translations(tv_id))
    out = {}
    for loc, items in texts.items():
        code, plans = langs.tmdb_code(loc), []
        title, ov = items.get(SHOW, ("", ""))
        if code in skip_show:
            title = ov = ""
        if langs.base(code) == tv.get("original_language"):
            title = ""  # TMDB leaves it blank because the original title already is in this language
        f = empty_fields(show_index, code, title, ov)
        if f:
            plans.append({"key": "%s:show:%s" % (tv_id, code), "s": 0, "n": 0, "show": True, "fields": f, "src": "show"})
        for (sid, s, n), index in ep_index:
            f = empty_fields(index, code, *items.get(sid, ("", "")))
            if f:
                plans.append({"key": "%s:%s:%s:%s" % (tv_id, s, n, code), "s": s, "n": n, "fields": f, "src": str(sid)})
        if plans:
            out.setdefault(code, []).extend(plans)
    return out, len(ep_index)
