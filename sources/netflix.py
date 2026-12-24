"""Netflix source: Arabic episode titles/synopses through Netflix's public (no-login) web GraphQL.

Method (verified live Dec 2026, from Abu3safeer's userscript "Netflix Episode title and description
Extractor"): warm anonymous session cookies with one GET of a public title page, then POST the
persisted queries PreviewModalEpisodeSelector (seasons) and PreviewModalEpisodeSelectorSeasonEpisodes
(episodes, up to 100 per season) to https://web.prod.cloud.netflix.com/graphql with the wanted locale.
No account is needed and every episode of every season is returned (the public title page only
shows the first 10 per season).

Normalized episode shape (same as sources/crunchyroll.py):
  {"season_number", "episode_number", "episode_label", "season_title",
   "title", "description", "air_date", "is_special", "title_en", "netflix_id"}
"""
import http.client
import http.cookiejar
import json
import logging
import re
import threading
import time
import urllib.request

import requests

log = logging.getLogger("sync")

GRAPHQL = "https://web.prod.cloud.netflix.com/graphql"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/131.0.0.0 Safari/537.36")
SEASONS_QID = "b1213a1e-19d0-42e6-aeed-7a29d855346c"
EPISODES_QID = "314df063-5a11-4b60-87d5-765ea6e3fc91"
TITLE_QID = "eb2fd9da-b94d-40d2-b470-a04c7b93fca7"  # the query of the public title page


class NetflixError(Exception):
    pass


class NetflixClient:
    """Thread-safe enough for a ThreadPoolExecutor: one shared cookie jar, urllib openers are stateless."""

    def __init__(self, country="sa", timeout=30, warm_id="80097594"):
        self.country = country
        self.timeout = timeout
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))
        # Kept-alive connections: hundreds of new TLS connections in a minute make Netflix drop them all.
        self.session = requests.Session()
        self.session.mount("https://", requests.adapters.HTTPAdapter(pool_connections=4, pool_maxsize=6))
        self._pace_lock, self._next_call = threading.Lock(), 0.0
        self._warm_lock = threading.Lock()
        self._warmed = False
        self.warm_id = warm_id

    def _get(self, url, lang="ar-SA,ar;q=0.9"):
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": lang,
                                                   "Accept": "text/html,application/xhtml+xml"})
        body = b""
        for attempt in range(3):  # Netflix sometimes closes the connection before the end of the page
            try:
                with self.opener.open(req, timeout=self.timeout) as r:
                    return r.read().decode("utf-8", "replace")
            except http.client.IncompleteRead as e:
                body = max(body, e.partial, key=len)
                time.sleep(attempt + 1)
            except (OSError, http.client.HTTPException):  # timeout, reset, HTTP 5xx
                if attempt == 2:
                    raise
                time.sleep(5 * (attempt + 1))
        return body.decode("utf-8", "replace")  # cookies and nearly the whole page are there

    def _pace(self, gap=0.12):
        with self._pace_lock:
            at = max(time.time(), self._next_call)
            self._next_call = at + gap
        time.sleep(max(0, at - time.time()))

    def warm(self, title_id=None):
        with self._warm_lock:
            if self._warmed and not title_id:
                return
            # robots.txt sets the same visitor cookies as a 1 MB title page
            url = "https://www.netflix.com/" + ("%s/title/%s" % (self.country, title_id) if title_id else "robots.txt")
            for attempt in range(4):
                try:
                    self.session.get(url, headers={"User-Agent": UA, "Accept-Language": "ar-SA,ar;q=0.9"}, timeout=self.timeout)
                    break
                except requests.RequestException as e:
                    if attempt == 3:
                        raise NetflixError("not reachable: %r" % e)
                    time.sleep((5, 30, 90)[attempt])
            self._warmed = True

    def page(self, path, lang="ar-SA,ar;q=0.9"):
        return self._get("https://www.netflix.com/%s" % path.lstrip("/"), lang)

    def graphql(self, payload, locale):
        self.warm()
        body = json.dumps(payload).encode()
        headers = {"User-Agent": UA, "Accept": "application/json", "Content-Type": "application/json",
                   "Origin": "https://www.netflix.com", "Referer": "https://www.netflix.com/",
                   "Accept-Language": locale, "x-netflix-user-locale": locale}
        last = None
        for attempt in range(5):
            self._pace()
            try:
                r = self.session.post(GRAPHQL, data=body, headers=headers, timeout=self.timeout)
                if r.status_code == 200:
                    return r.json()
                last = "HTTP %s" % r.status_code
                if r.status_code not in (429, 500, 502, 503, 504):
                    raise NetflixError(last)
                ra = str(r.headers.get("Retry-After") or "")
                if ra.isdigit() and int(ra) > 120:
                    break  # the show is tried again hours later
                time.sleep(max(int(ra) if ra.isdigit() else 0, 3 * (attempt + 1) ** 2))
            except (requests.RequestException, ValueError) as e:
                last = e
                time.sleep((2, 15, 45, 90, 0)[attempt])  # refused connections need a real pause
        raise NetflixError("graphql kept failing: %r" % last)

    # ------------------------------------------------------------------ queries
    def seasons(self, show_id, locale="ar-SA"):
        """Return the raw video node (title, seasons...) or None when the id is not a series."""
        payload = {"operationName": "PreviewModalEpisodeSelector",
                   "variables": {"seasonCount": 100, "showId": int(show_id), "locale": locale},
                   "extensions": {"persistedQuery": {"id": SEASONS_QID, "version": 102}}}
        data = self.graphql(payload, locale)
        vids = (data.get("data") or {}).get("videos") or []
        return vids[0] if vids and vids[0] else None

    def season_episodes(self, season_id, locale="ar-SA"):
        payload = {"operationName": "PreviewModalEpisodeSelectorSeasonEpisodes",
                   "variables": {"seasonId": int(season_id), "count": 100, "opaqueImageFormat": "JPG",
                                 "artworkContext": {}, "locale": locale},
                   "extensions": {"persistedQuery": {"id": EPISODES_QID, "version": 102}}}
        data = self.graphql(payload, locale)
        vids = (data.get("data") or {}).get("videos") or []
        edges = ((vids[0] or {}).get("episodes") or {}).get("edges") if vids else None
        return [e["node"] for e in (edges or []) if e and e.get("node")]

    def show_text(self, show_id, locale):
        """(title, synopsis) of the show itself in one locale; ("", "") when Netflix has none."""
        i = int(show_id)
        payload = {"operationName": "LodpTitleAndPlansPageQuery",
                   "variables": {"videoId": i, "titleId": "Video:%d" % i, "opaqueImageFormat": "JPG",
                                 "transparentImageFormat": "PNG", "thumbnailVideoId": i,
                                 "hasValidThumbnailVideoId": False, "useBakedInPlayThumbnail": False,
                                 "useFromWatchSupplements": False, "isModernizedSignup": False},
                   "extensions": {"persistedQuery": {"id": TITLE_QID, "version": 102}}}
        for v in (self.graphql(payload, locale).get("data") or {}).get("videos") or []:
            if v and str(v.get("videoId")) == str(i):
                return (v.get("title") or "").strip(), (v.get("shortSynopsis") or "").strip()
        return "", ""

    @staticmethod
    def episode_text(node):
        return (node.get("title") or "").strip(), _synopsis(node).strip()


def season_list(video):
    out = []
    for edge in ((video or {}).get("seasons") or {}).get("edges") or []:
        node = (edge or {}).get("node")
        if node and node.get("videoId"):
            out.append(node)
    return out


def season_number(node, idx):
    """Netflix season nodes may carry 'number'; else parse 'Season 2'/'الموسم 2'/'Part 2'; else position."""
    for k in ("number", "seasonNumber"):
        if isinstance(node.get(k), int) and node[k] > 0:
            return node[k]
    t = node.get("title") or ""
    m = re.search(r"(?:season|series|part|volume|vol\.?|book|موسم|الموسم|الجزء)\s*(\d+)", t, re.I)
    return int(m.group(1)) if m else idx


def _synopsis(node):
    cs = node.get("contextualSynopsis") or {}
    return (cs.get("text") if isinstance(cs, dict) else "") or ""


class NetflixSource:
    name = "netflix"

    def __init__(self, locale="ar-SA", en_locale="en-US", client=None):
        self.locale = locale
        self.en_locale = en_locale
        self.client = client or NetflixClient()

    def show(self, show_id, with_english=True):
        """Return dict(show_id, title, title_en, seasons=[{season_number, title, video_id, episodes:[...]}])
        or None when the id is not a series."""
        c = self.client
        ar = c.seasons(show_id, self.locale)
        seasons = season_list(ar)
        if not seasons:
            return None
        en = c.seasons(show_id, self.en_locale) if with_english else None
        out = {"show_id": str(show_id), "title": (ar or {}).get("title") or "",
               "title_en": (en or {}).get("title") or "", "seasons": []}
        en_titles = {x["videoId"]: x.get("title") or "" for x in season_list(en)}
        for i, sn in enumerate(seasons, 1):
            ar_eps = c.season_episodes(sn["videoId"], self.locale)
            en_eps = {e.get("videoId"): e for e in c.season_episodes(sn["videoId"], self.en_locale)} if with_english else {}
            eps = []
            for e in ar_eps:
                ee = en_eps.get(e.get("videoId")) or {}
                eps.append({"netflix_id": e.get("videoId"), "episode_number": e.get("number") or 0,
                            "title": (e.get("title") or "").strip(), "description": _synopsis(e).strip(),
                            "title_en": (ee.get("title") or "").strip(), "description_en": _synopsis(ee).strip(),
                            "runtime": (e.get("displayRuntimeSec") or e.get("runtimeSec") or None),
                            "available_from": (e.get("availabilityStartTime") or "")[:10]})
            en_t = en_titles.get(sn["videoId"], "")
            out["seasons"].append({"season_number": season_number({"title": en_t, **{k: v for k, v in sn.items() if k != "title"}}, i)
                                   if en_t else season_number(sn, i), "title": sn.get("title") or "", "title_en": en_t,
                                   "video_id": sn["videoId"], "episodes": eps})
        return out

    def episodes(self, series_id):
        data = self.show(series_id)
        eps = []
        for s in (data or {}).get("seasons") or []:
            for e in s["episodes"]:
                eps.append({"season_number": s["season_number"], "episode_number": e["episode_number"],
                            "episode_label": str(e["episode_number"]), "season_title": s["title"],
                            "title": e["title"], "description": e["description"], "air_date": "",
                            "is_special": False, "title_en": e["title_en"], "netflix_id": e["netflix_id"]})
        return eps, "netflix-graphql"
