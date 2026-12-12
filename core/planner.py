"""Plan builder: compare a source (Crunchyroll) episode list with TMDB and output a VERIFIED map.

Every plan entry says exactly which TMDB episode receives which Arabic text. Matching never relies on
sequential numbering alone:
  1. candidate = matching.match_episode (air date +-2 days first, then number with an air-date guard);
  2. verification = the source English title compared with the TMDB English episode name, plus
     air-date distance and number agreement;
  3. only "verified" entries go into "entries"; anything ambiguous goes to "needs_review",
     anything without a candidate to "unmatched" (never guessed).
"""
import re
from datetime import date
from difflib import SequenceMatcher

from . import matching
from .engine import FINAL, check_show_title, now, tmdb_regular_episodes
from .textclean import usable_overview, usable_title
from .tmdb_api import existing_translation, fields_to_fill

PLAN_VERSION = 1


def _d(s):
    try:
        return date.fromisoformat(str(s)[:10])
    except (TypeError, ValueError):
        return None


def _norm_title(t):
    t = (t or "").lower()
    t = re.sub(r"[\"'\u2018\u2019\u201c\u201d!?.,:;\-\u2013\u2014()\[\]]", " ", t)
    return re.sub(r"\s+", " ", t).strip()


GENERIC_EN = re.compile(r"^\s*(episode|ep\.?)\s*\d+\s*$", re.I)


def title_similarity(a, b):
    a, b = _norm_title(a), _norm_title(b)
    if not a or not b or GENERIC_EN.match(a) or GENERIC_EN.match(b):
        return None  # cannot compare
    return round(SequenceMatcher(None, a, b).ratio(), 3)


def verify(src, te, method):
    """Return (verdict, reasons). verdict in verified | needs_review."""
    reasons = []
    ad, td = _d(src.get("air_date")), _d(te.get("air_date"))
    days = abs((ad - td).days) if ad and td else None
    same_num = te.get("episode_number") == src.get("episode_number")
    sim = title_similarity(src.get("title_en"), te.get("name"))
    if days is not None:
        reasons.append("air_date_diff=%sd" % days)
    reasons.append("number_%s" % ("same" if same_num else "diff"))
    if sim is not None:
        reasons.append("title_sim=%.2f" % sim)
    strong_title = sim is not None and sim >= 0.6
    weak_title = sim is not None and sim < 0.35
    date_ok = days is not None and days <= 2
    if date_ok and (strong_title or (same_num and not weak_title) or (sim is None and same_num)):
        return "verified", reasons
    if date_ok and sim is None and method == "air_date":
        return "verified", reasons + ["unique_air_date"]
    if days is None and strong_title and same_num:
        return "verified", reasons
    if date_ok and strong_title:
        return "verified", reasons
    return "needs_review", reasons


def build_show_plan(t, tmdb_tv, src_eps, src_eps_en=None, synced=None, lang="ar-SA", canon=None,
                    name="", source="crunchyroll", series_id="", series_slug="", check_live=True):
    synced = synced or {"episodes": {}}
    canon = canon or {}
    tv, tm_eps = tmdb_regular_episodes(t, tmdb_tv)
    en_by_id = {e.get("cr_id"): e for e in (src_eps_en or [])}
    missing_title = check_show_title(t, tmdb_tv, lang, en_name=tv.get("name", ""), cr_slug=series_slug,
                                     cr_id=series_id, source=source)
    plan = {"version": PLAN_VERSION, "name": name, "source": source, "series_id": series_id,
            "series_slug": series_slug, "tmdb_tv": tmdb_tv, "tmdb_name": tv.get("name"), "lang": lang,
            "built_at": now(), "show_title_missing_arabic": missing_title,
            "stats": {}, "entries": [], "needs_review": [], "unmatched": [], "already_done": 0,
            "specials_skipped": []}
    regular = []
    for e in src_eps:
        if matching.is_special(e):
            plan["specials_skipped"].append({"cr_episode_id": e.get("cr_id"), "cr_label": e.get("episode_label"),
                                             "season_title": e.get("season_title"), "air_date": e.get("air_date")})
        else:
            regular.append(e)
    regular.sort(key=lambda e: (e.get("air_date") or "", e.get("season_number") or 0, e.get("episode_number") or 0))
    taken = {}
    for e in regular:
        title, ov = usable_title(e.get("title")), usable_overview(e.get("description"))
        if not title and not ov:
            continue
        en = en_by_id.get(e.get("cr_id")) or {}
        src = dict(e, title_en=en.get("title") or "")
        base = {"cr_episode_id": e.get("cr_id"), "cr_season": e.get("season_number"),
                "cr_episode": e.get("episode_number"), "cr_label": e.get("episode_label"),
                "cr_air_date": e.get("air_date"), "cr_title_en": src["title_en"]}
        method, te = matching.match_episode(tm_eps, e.get("season_number"), e.get("episode_number"), e.get("air_date"), 2)
        if not method:
            plan["unmatched"].append(dict(base, reason=te, ar_name=title))
            continue
        verdict, reasons = verify(src, te, method)
        s, n = te["season_number"], te["episode_number"]
        entry = dict(base, tmdb_tv=tmdb_tv, season=s, episode=n, tmdb_air_date=te.get("air_date"),
                     tmdb_name_en=te.get("name"), ar_name=title, ar_overview=ov, match_method=method,
                     verification=reasons, canon=(canon.get(str(s)) or {}).get(str(n)))
        key = "%s:%s:%s:%s" % (tmdb_tv, s, n, lang)
        if key in taken:
            entry["reason"] = "two Crunchyroll episodes map to the same TMDB episode (%s)" % taken[key]
            plan["needs_review"].append(entry)
            continue
        taken[key] = e.get("cr_id")
        if ((synced.get("episodes") or {}).get(key) or {}).get("status") in FINAL:
            plan["already_done"] += 1
            continue
        if verdict != "verified":
            entry["reason"] = "match not confirmed by air date + title/number"
            plan["needs_review"].append(entry)
            continue
        rec = (synced.get("episodes") or {}).get(key) or {}
        if rec.get("status") in FINAL:
            plan["already_done"] += 1
            continue
        if check_live:
            f = fields_to_fill(existing_translation(t.episode_translations(tmdb_tv, s, n), lang), title, ov)
            if not f:
                plan["already_done"] += 1
                continue
            entry["fill"] = sorted(f)
            if "name" not in f:
                entry["ar_name"] = ""
            if "overview" not in f:
                entry["ar_overview"] = ""
        plan["entries"].append(entry)
    plan["entries"].sort(key=lambda x: (x["season"], x["episode"]))
    plan["stats"] = {"to_fill": len(plan["entries"]), "needs_review": len(plan["needs_review"]),
                     "unmatched": len(plan["unmatched"]), "already_done": plan["already_done"],
                     "specials_skipped": len(plan["specials_skipped"])}
    return plan
