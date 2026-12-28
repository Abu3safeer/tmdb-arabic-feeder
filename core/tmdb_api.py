"""Minimal TMDB API v3 client (read-only) + translation helpers."""
import logging
import time

import requests

log = logging.getLogger("sync")
API = "https://api.themoviedb.org/3"


class TMDBError(Exception):
    pass


class TMDB:
    def __init__(self, key, session=None, pause=0.25):
        if not key or "PUT_YOUR" in key:
            raise TMDBError("missing TMDB API key in config.json / مفتاح TMDB غير موجود في config.json")
        self.key = key.strip()
        self.s = session or requests.Session()
        self.pause = pause
        self._cache = {}

    def _auth(self, params):
        headers = {"Accept": "application/json"}
        if self.key.startswith("eyJ"):  # v4 "API Read Access Token" also works
            headers["Authorization"] = "Bearer " + self.key
        else:
            params = dict(params, api_key=self.key)
        return params, headers

    def get(self, path, use_cache=True, **params):
        ck = (path, tuple(sorted(params.items())))
        if use_cache and ck in self._cache:
            return self._cache[ck]
        p, h = self._auth(params)
        for attempt in range(4):
            try:
                r = self.s.get(API + path, params=p, headers=h, timeout=30)
            except (requests.ConnectionError, requests.Timeout):
                if attempt == 3:
                    raise
                self.s.close()  # new connection for the next try
                time.sleep(3 * (attempt + 1))
                continue
            if r.status_code == 429:
                time.sleep(int(r.headers.get("Retry-After", "3")) + 1)
                continue
            if r.status_code == 401:
                raise TMDBError("TMDB API key rejected (401) / مفتاح TMDB غير صحيح")
            if r.status_code == 404:
                return None
            if r.status_code >= 500 and attempt < 3:
                time.sleep(3 * (attempt + 1))
                continue
            r.raise_for_status()
            time.sleep(self.pause)
            data = r.json()
            if use_cache:
                self._cache[ck] = data
            return data
        raise TMDBError("TMDB API kept failing for " + path)

    def validate(self):
        return self.get("/configuration") is not None

    def search_tv(self, query, year=None):
        params = {"query": query, "include_adult": "false", "language": "en-US", "page": 1}
        if year:
            params["first_air_date_year"] = year
        data = self.get("/search/tv", **params) or {}
        return data.get("results") or []

    def tv(self, tv_id):
        return self.get("/tv/%s" % tv_id, language="en-US")

    def season(self, tv_id, season):
        return self.get("/tv/%s/season/%s" % (tv_id, season), language="en-US")

    def tv_translations(self, tv_id):
        return self.get("/tv/%s/translations" % tv_id, use_cache=False)

    def episode_translations(self, tv_id, season, episode):
        return self.get("/tv/%s/season/%s/episode/%s/translations" % (tv_id, season, episode), use_cache=False)

    def search_movie(self, query, year=None):
        params = {"query": query, "include_adult": "false", "language": "en-US", "page": 1}
        if year:
            params["year"] = year
        data = self.get("/search/movie", **params) or {}
        return data.get("results") or []

    def movie(self, movie_id):
        return self.get("/movie/%s" % movie_id, language="en-US")

    def movie_translations(self, movie_id):
        return self.get("/movie/%s/translations" % movie_id, use_cache=False)

    def find_imdb(self, imdb_id):
        return self.get("/find/%s" % imdb_id, external_source="imdb_id") or {}


def existing_translation(payload, lang="ar-SA"):
    """Return (name, overview) already on TMDB for exactly this language-country."""
    iso639, _, iso3166 = lang.partition("-")
    for t in (payload or {}).get("translations") or []:
        if t.get("iso_639_1") == iso639 and (not iso3166 or t.get("iso_3166_1") == iso3166):
            d = t.get("data") or {}
            return (d.get("name") or "").strip(), (d.get("overview") or "").strip()
    return "", ""


def fields_to_fill(existing, title, overview, force=False, fill_title=True, fill_overview=True):
    """Never overwrite: only return fields that are empty on TMDB (unless force)."""
    from .tmdb_web import is_placeholder
    cur_name, cur_overview = existing
    if is_placeholder(cur_name):
        cur_name = ""  # "الحلقة 12" is TMDB's generic filler, not a real Arabic title
    if is_placeholder(title):
        title = ""  # never push a generic "Episode N" title
    out = {}
    if fill_title and title and (force or not cur_name) and cur_name != title:
        out["name"] = title
    if fill_overview and overview and (force or not cur_overview) and cur_overview != overview:
        out["overview"] = overview
    return out
