"""Discover newly released episodes on Crunchyroll (Arabic locale).

Primary source: the same public JSON API the Crunchyroll website itself calls
(/content/v2/discover/browse?sort_by=newly_added&type=episode&locale=ar-SA) with an
anonymous guest token, exactly like an anonymous visitor's browser. No account,
no API key and no secret is needed.
Fallback: open https://www.crunchyroll.com/ar/videos/new in the persistent browser,
capture the JSON responses the page receives, and (last resort) read episode links
from the page and fetch their metadata through the browser's own session.
"""
import logging
import re
import uuid
from datetime import datetime, timedelta, timezone

log = logging.getLogger("sync")

BASE = "https://www.crunchyroll.com"
NEW_PAGE = BASE + "/ar/videos/new"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
DEFAULT_ANON_CLIENT = "cr_web"  # public id from the site's own page config (not a secret)


def parse_dt(value):
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    if dt.year >= 9000:  # Crunchyroll uses 9998-... as "never"
        return None
    return dt


def normalize_item(item):
    """Turn a Crunchyroll episode JSON object into a flat dict, or None."""
    if not isinstance(item, dict):
        return None
    em = item.get("episode_metadata")
    if item.get("type") != "episode" or not isinstance(em, dict):
        return None
    if em.get("is_clip"):
        return None
    try:
        ep_num = em.get("episode_number")
        ep_num = int(ep_num) if ep_num is not None else None
    except (TypeError, ValueError):
        ep_num = None
    air = parse_dt(em.get("episode_air_date"))
    release = (parse_dt(em.get("premium_available_date")) or parse_dt(em.get("availability_starts"))
               or parse_dt(em.get("free_available_date")) or air)
    versions = em.get("versions") or []
    original_audio = None
    for v in versions:
        if isinstance(v, dict) and v.get("original"):
            original_audio = v.get("audio_locale")
    return {
        "cr_id": item.get("id"),
        "series_id": em.get("series_id"),
        "series_title": em.get("series_title") or "",
        "series_slug": em.get("series_slug_title") or "",
        "season_title": em.get("season_title") or "",
        "season_number": em.get("season_number"),
        "episode_number": ep_num,
        "episode_label": em.get("episode") or "",
        "title": item.get("title") or "",
        "description": item.get("description") or "",
        "air_date": air.date().isoformat() if air else None,
        "release": release.isoformat() if release else None,
        "audio_locale": em.get("audio_locale"),
        "original_audio": original_audio,
        "is_special": str(em.get("episode") or "").strip().upper() in ("SP", "OVA", "OAD"),
    }


def extract_items(payload):
    """Accept browse/objects responses (dict with 'data') or a plain list."""
    data = payload.get("data") if isinstance(payload, dict) else payload
    out = []
    for item in data or []:
        n = normalize_item(item)
        if n:
            out.append(n)
    return out


def filter_recent(items, lookback_hours=48, max_air_age_days=10, now=None):
    """Keep only new episodes and drop duplicate dub/sub entries of the same episode."""
    now = now or datetime.now(timezone.utc)
    since = now - timedelta(hours=lookback_hours)
    oldest_air = (now - timedelta(days=max_air_age_days)).date().isoformat()
    best = {}
    for it in items:
        if it["episode_number"] is None or not it["series_id"]:
            continue
        rel = parse_dt(it["release"])
        if not rel or rel < since or rel > now + timedelta(hours=1):
            continue
        if it["air_date"] and it["air_date"] < oldest_air:
            continue  # an old episode newly added to the catalogue: not a new episode
        k = (it["series_id"], it["season_number"], it["episode_number"])
        cur = best.get(k)
        if cur is None or _rank(it) > _rank(cur):
            best[k] = it
    return sorted(best.values(), key=lambda x: x["release"] or "")


def _rank(it):
    is_orig = 1 if it.get("original_audio") and it.get("audio_locale") == it.get("original_audio") else 0
    is_ja = 1 if it.get("audio_locale") == "ja-JP" else 0
    has_ar = 1 if re.search(r"[\u0600-\u06FF]", it.get("title", "") + it.get("description", "")) else 0
    return (has_ar, is_orig, is_ja)


class CrunchyrollAPI:
    """Anonymous client. 'http' is either a requests.Session or a Playwright APIRequestContext."""

    def __init__(self, http, locale="ar-SA", playwright=False):
        self.http = http
        self.locale = locale
        self.playwright = playwright
        self.token = None

    def _get(self, url, params=None, headers=None):
        if self.playwright:
            r = self.http.get(url, params=params, headers=headers or {})
            if not r.ok:
                raise RuntimeError("HTTP %s for %s" % (r.status, url))
            return r
        r = self.http.get(url, params=params, headers=headers or {}, timeout=30)
        r.raise_for_status()
        return r

    def _text(self, r):
        return r.text() if self.playwright else r.text

    def _json(self, r):
        return r.json()

    def anon_client_id(self):
        try:
            html = self._text(self._get(BASE + "/ar", headers={"User-Agent": UA}))
            m = re.search(r'anonClientId\\?"\s*:\s*\\?"([^"\\]+)', html)
            if m:
                return m.group(1)
        except Exception as e:  # noqa: BLE001
            log.debug("could not read client id from page: %s", e)
        return DEFAULT_ANON_CLIENT

    def login_anonymous(self):
        import base64
        cid = self.anon_client_id()
        basic = base64.b64encode((cid + ":").encode()).decode()
        form = {"grant_type": "client_id", "device_id": str(uuid.uuid4()), "device_type": "Chrome on Windows"}
        headers = {"Authorization": "Basic " + basic, "User-Agent": UA,
                   "Content-Type": "application/x-www-form-urlencoded"}
        if self.playwright:
            r = self.http.post(BASE + "/auth/v1/token", form=form, headers=headers)
            if not r.ok:
                raise RuntimeError("token HTTP %s" % r.status)
        else:
            r = self.http.post(BASE + "/auth/v1/token", data=form, headers=headers, timeout=30)
            r.raise_for_status()
        self.token = self._json(r)["access_token"]

    def _auth_get(self, path, params):
        if not self.token:
            self.login_anonymous()
        headers = {"Authorization": "Bearer " + self.token, "User-Agent": UA}
        return self._json(self._get(BASE + path, params=params, headers=headers))

    def browse_new(self, pages=3, per_page=100):
        items = []
        for p in range(pages):
            data = self._auth_get("/content/v2/discover/browse", {
                "start": p * per_page, "n": per_page, "sort_by": "newly_added",
                "type": "episode", "locale": self.locale})
            batch = extract_items(data)
            items.extend(batch)
            if len(data.get("data") or []) < per_page:
                break
        return items

    def objects(self, ids):
        out = []
        for i in range(0, len(ids), 50):
            chunk = ",".join(ids[i:i + 50])
            data = self._auth_get("/content/v2/cms/objects/" + chunk, {"locale": self.locale})
            out.extend(extract_items(data))
        return out


def discover_via_requests(locale):
    import requests
    s = requests.Session()
    s.headers["User-Agent"] = UA
    api = CrunchyrollAPI(s, locale=locale)
    return api.browse_new()


def discover_via_browser(context, locale, wait_ms=15000):
    """Open the Arabic 'new' page in the persistent browser and capture its JSON."""
    captured = []

    def on_response(resp):
        url = resp.url
        if "/content/v2/" in url and ("discover/browse" in url or "cms/objects" in url):
            try:
                captured.extend(extract_items(resp.json()))
            except Exception:  # noqa: BLE001
                pass

    page = context.new_page()
    page.on("response", on_response)
    try:
        page.goto(NEW_PAGE, wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(wait_ms)
        for _ in range(4):
            page.mouse.wheel(0, 2500)
            page.wait_for_timeout(2500)
        if captured:
            log.info("Crunchyroll (browser JSON): %d items", len(captured))
            return captured
        # DOM fallback: collect /watch/<ID> links then ask the API through the browser session
        hrefs = page.eval_on_selector_all("a[href*='/watch/']", "els => els.map(e => e.getAttribute('href'))")
        ids = []
        for h in hrefs or []:
            m = re.search(r"/watch/([A-Z0-9]+)", h or "")
            if m and m.group(1) not in ids:
                ids.append(m.group(1))
        log.info("Crunchyroll (DOM fallback): %d episode links", len(ids))
        if not ids:
            return []
        api = CrunchyrollAPI(context.request, locale=locale, playwright=True)
        return api.objects(ids)
    finally:
        page.close()



# ------------------------------------------------------------------ full series (backfill)
def _norm_cms(item, season_meta):
    num = item.get("episode_number")
    try:
        num = int(num) if num is not None else None
    except (TypeError, ValueError):
        num = None
    air = parse_dt(item.get("episode_air_date")) or parse_dt(item.get("premium_available_date"))
    lab = str(item.get("episode") or "").strip()
    return {
        "cr_id": item.get("id"), "season_id": item.get("season_id"),
        "season_title": item.get("season_title") or season_meta.get("title") or "",
        "season_number": item.get("season_number") or season_meta.get("season_number"),
        "episode_number": num, "episode_label": lab,
        "title": item.get("title") or "", "description": item.get("description") or "",
        "air_date": air.date().isoformat() if air else None,
        "audio_locale": item.get("audio_locale") or season_meta.get("audio_locale"),
        "is_special": lab.upper() in ("SP", "OVA", "OAD") or bool(season_meta.get("is_special")),
    }


def fetch_series_episodes(series_id, locale="ar-SA", session=None):
    """All episodes of one Crunchyroll series (Arabic metadata), one entry per episode:
    dubbed copies of a season are dropped when the ja-JP (subbed) season exists, and the
    copy that carries Arabic text wins on duplicates."""
    import requests
    s = session or requests.Session()
    s.headers["User-Agent"] = UA
    api = CrunchyrollAPI(s, locale=locale)
    seasons = api._auth_get("/content/v2/cms/series/%s/seasons" % series_id, {"locale": locale}).get("data") or []
    out = []
    for se in seasons:
        audio = se.get("audio_locale") or ""
        if audio and audio != "ja-JP":
            if any((o.get("season_number") == se.get("season_number") and o.get("audio_locale") == "ja-JP")
                   for o in seasons if o is not se):
                continue
        data = api._auth_get("/content/v2/cms/seasons/%s/episodes" % se["id"], {"locale": locale}).get("data") or []
        out.extend(_norm_cms(it, se) for it in data)
    best = {}
    for e in out:
        k = (e["season_id"] if e["is_special"] else e["season_number"], e["episode_number"], e["episode_label"])
        has_ar = bool(re.search(r"[\u0600-\u06FF]", e["title"] + e["description"]))
        if k not in best or (has_ar and not best[k][0]):
            best[k] = (has_ar, e)
    return [v[1] for v in best.values()]


class CrunchyrollSource:
    """Source interface used by the runners (see sources/__init__.py)."""
    name = "crunchyroll"

    def __init__(self, locale="ar-SA", cache_dir=None):
        self.locale = locale
        self.cache_dir = cache_dir

    def episodes(self, series_id):
        import json
        import os
        cache = os.path.join(self.cache_dir, "%s.json" % series_id) if self.cache_dir else None
        try:
            eps = fetch_series_episodes(series_id, self.locale)
            if cache:
                os.makedirs(self.cache_dir, exist_ok=True)
                with open(cache, "w", encoding="utf-8") as f:
                    json.dump(eps, f, ensure_ascii=False, indent=1)
            return eps, "api"
        except Exception as e:  # noqa: BLE001
            if cache and os.path.exists(cache):
                log.warning("Crunchyroll API failed for %s (%s) -> cached copy", series_id, repr(e)[:150])
                with open(cache, encoding="utf-8") as f:
                    return json.load(f), "cache"
            raise
