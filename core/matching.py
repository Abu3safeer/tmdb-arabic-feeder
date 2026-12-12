"""Match a Crunchyroll episode to a TMDB show / season / episode."""
import logging
import re
from datetime import date
from difflib import SequenceMatcher

from .textclean import normalize_name

log = logging.getLogger("sync")


def _d(s):
    try:
        return date.fromisoformat(str(s)[:10])
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------- shows
def lookup_override(show_map, ep):
    """Return (found, tmdb_id or None, forced_season) from show_map.json."""
    for k in (ep.get("series_slug"), ep.get("series_title"), ep.get("series_id")):
        if k and k in show_map:
            v = show_map[k]
            if v is None:
                return True, None, None
            if isinstance(v, dict):
                return True, int(v["tmdb_id"]), v.get("season")
            return True, int(v), None
    # case-insensitive title match
    lowered = {str(k).lower(): v for k, v in show_map.items() if not str(k).startswith("_")}
    for k in (ep.get("series_slug"), ep.get("series_title")):
        if k and k.lower() in lowered:
            return lookup_override({k: lowered[k.lower()]}, {"series_slug": k})
    return False, None, None


def search_queries(series_title, slug=""):
    qs, year = [], None
    m = re.search(r"\((19|20)\d{2}\)", series_title or "")
    if m:
        year = int(m.group(0)[1:5])
    base = re.sub(r"\((19|20)\d{2}\)", "", series_title or "").strip()
    for q in (base, re.sub(r"\s*(season|part)\s*\d+.*$", "", base, flags=re.I),
              base.split(":")[0], (slug or "").replace("-", " ")):
        q = q.strip()
        if q and q not in qs:
            qs.append(q)
    return qs, year


def score_candidate(cand, series_title, air_date=None):
    target = normalize_name(series_title)
    names = [cand.get("name", ""), cand.get("original_name", "")]
    sim = max(SequenceMatcher(None, target, normalize_name(n)).ratio() for n in names)
    score = sim * 100
    if 16 in (cand.get("genre_ids") or []):
        score += 15
    if "JP" in (cand.get("origin_country") or []):
        score += 10
    if cand.get("original_language") == "ja":
        score += 5
    fad, ad = _d(cand.get("first_air_date")), _d(air_date)
    if fad and ad and fad > ad:
        score -= 40  # show cannot start after the episode aired
    score += min(cand.get("popularity") or 0, 50) / 10
    return score, sim


def rank_candidates(results, series_title, air_date=None):
    ranked = []
    for c in results:
        sc, sim = score_candidate(c, series_title, air_date)
        ranked.append((sc, sim, c))
    ranked.sort(key=lambda x: x[0], reverse=True)
    return ranked


# -------------------------------------------------------------- episodes
SPECIAL_RE = re.compile(r"\b(OVA|OAD|ONA|specials?|SP|recap|movie|film)\b|حلقة خاصة|حلقات خاصة|خاصة|أوفا|فيلم", re.I)


def is_special(ep):
    """True for Crunchyroll OVA/special/recap items that must never match a regular episode.

    Crunchyroll keeps OVAs in their own season (e.g. Black Clover "SP" 2018-11-25) whose
    episode_number restarts at 1, so number- or date-based matching could hit a regular episode.
    """
    num = ep.get("episode_number")
    if num in (None, 0, "0", ""):
        return True
    if ep.get("season_number") in (0, "0"):
        return True
    lab = str(ep.get("episode_label") if ep.get("episode_label") not in (None, "") else num).strip()
    if lab and not re.fullmatch(r"[0-9]+", lab):
        return True  # "SP", "OVA", "12.5" ...
    if ep.get("is_special"):
        return True
    if SPECIAL_RE.search(ep.get("season_title") or ""):
        return True
    return False


def match_episode(tmdb_eps, cr_season, cr_episode, cr_air, tol_days=2):
    """Pick the TMDB episode for a Crunchyroll episode.

    1) air date within +-tol_days (anime seasons often differ between CR and TMDB)
    2) same season/episode number (only if TMDB air date agrees or is unknown)
    3) absolute episode number across regular seasons (same air-date guard)
    Returns (method, episode_dict) or (None, reason).
    """
    if not cr_episode:
        return None, "special/OVA (no regular episode number): skipped"
    eps = [e for e in tmdb_eps if (e.get("season_number") or 0) > 0] or list(tmdb_eps)
    air = _d(cr_air)

    def close(e):
        ea = _d(e.get("air_date"))
        return ea is None or air is None or abs((ea - air).days) <= tol_days

    if air:
        dated = []
        for e in eps:
            ea = _d(e.get("air_date"))
            if ea is not None and abs((ea - air).days) <= tol_days:
                dated.append((abs((ea - air).days), e))
        if len(dated) == 1:
            return "air_date", dated[0][1]
        if dated:
            same_num = [e for _, e in dated if e.get("episode_number") == cr_episode]
            if len(same_num) == 1:
                return "air_date+number", same_num[0]
            same_both = [e for e in same_num if e.get("season_number") == cr_season]
            if len(same_both) == 1:
                return "air_date+number", same_both[0]
            best = min(d for d, _ in dated)
            tied = [e for d, e in dated if d == best]
            if len(tied) == 1:
                return "air_date(closest)", tied[0]
            return None, "ambiguous: %d TMDB episodes share that air date" % len(tied)

    for e in eps:
        if e.get("season_number") == cr_season and e.get("episode_number") == cr_episode:
            if close(e):
                return "number", e
            break

    ordered = sorted(eps, key=lambda e: (e.get("season_number") or 0, e.get("episode_number") or 0))
    if cr_episode and 0 < cr_episode <= len(ordered):
        e = ordered[cr_episode - 1]
        if close(e) and _d(e.get("air_date")) is not None:
            return "absolute", e
    return None, "no TMDB episode with matching air date/number"


def _has_dates(eps):
    return any(_d(e.get("air_date")) for e in eps)


def candidate_seasons(tv, cr_season, cr_air, forced_season=None, limit=3):
    """Which TMDB seasons to download (keeps API calls low for long shows)."""
    seasons = [s for s in (tv or {}).get("seasons") or [] if (s.get("season_number") or 0) > 0]
    if forced_season is not None:
        return [int(forced_season)]
    air = _d(cr_air)
    started = [s for s in seasons if not air or not _d(s.get("air_date")) or _d(s.get("air_date")) <= air + _tol(7)]
    started.sort(key=lambda s: s.get("season_number"), reverse=True)
    picked = [s["season_number"] for s in started[:limit]]
    if cr_season and any(s.get("season_number") == cr_season for s in seasons) and cr_season not in picked:
        picked.append(cr_season)
    return picked


def _tol(days):
    from datetime import timedelta
    return timedelta(days=days)
