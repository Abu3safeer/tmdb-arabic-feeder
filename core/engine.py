"""Source-independent backfill engine: plan (read-only, TMDB API) and edit (TMDB website).

A *source* yields normalized episodes:
  {season_number, episode_number, episode_label, season_title, title, description, air_date, is_special}
Only the episode Arabic title and overview are ever written. Existing Arabic text on TMDB is never
overwritten (TMDB's generic "الحلقة N" counts as empty), locked fields are skipped, OVA/specials are
never matched to regular episodes.
"""
import logging
import os
import random
import time
from datetime import datetime, timezone

from . import matching, tmdb_web
from .state import load_json, save_json
from .textclean import usable_overview, usable_title
from .tmdb_api import existing_translation, fields_to_fill

log = logging.getLogger("sync")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATE_DIR = os.path.join(ROOT, "state")
SYNCED = os.path.join(STATE_DIR, "synced.json")
MISSING_SHOWS = os.path.join(STATE_DIR, "missing_show_titles.json")
FINAL = ("filled", "complete", "locked")


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def load_synced():
    st = load_json(SYNCED, {"episodes": {}})
    st.setdefault("episodes", {})
    return st


def save_synced(st):
    save_json(SYNCED, st)


# ------------------------------------------------------------------ show title check
def check_show_title(t, tv_id, lang="ar-SA", en_name="", cr_slug="", cr_id="", source="crunchyroll"):
    """Record shows whose MAIN title/overview has no Arabic translation on TMDB
    (state/missing_show_titles.json) so they can be filled by hand. Returns the missing fields."""
    iso639, _, iso3166 = lang.partition("-")
    name = ov = ""
    for tr in (t.tv_translations(tv_id) or {}).get("translations") or []:
        if tr.get("iso_639_1") == iso639 and (not iso3166 or tr.get("iso_3166_1") == iso3166):
            d = tr.get("data") or {}
            name, ov = (d.get("name") or "").strip(), (d.get("overview") or "").strip()
    missing = [k for k, v in (("name", name), ("overview", ov)) if not v]
    data = load_json(MISSING_SHOWS, {"shows": {}})
    data.setdefault("shows", {})
    key = str(tv_id)
    if missing:
        rec = data["shows"].get(key, {})
        rec.update({
            "tmdb_id": tv_id, "tmdb_url": "https://www.themoviedb.org/tv/%s" % tv_id,
            "tmdb_edit_url": "https://www.themoviedb.org/tv/%s/edit?active_nav_item=translations" % tv_id,
            "english_title": en_name, "missing": missing, "source": source,
            "crunchyroll_slug": cr_slug, "crunchyroll_id": cr_id,
            "crunchyroll_url": ("https://www.crunchyroll.com/ar/series/%s/%s" % (cr_id, cr_slug)) if cr_id else "",
            "checked_at": now(),
        })
        data["shows"][key] = rec
    elif key in data["shows"]:
        del data["shows"][key]  # filled meanwhile
    data["count"] = len(data["shows"])
    data["updated_at"] = now()
    save_json(MISSING_SHOWS, data)
    return missing


# ------------------------------------------------------------------ plan
def tmdb_regular_episodes(t, tv_id):
    tv = t.tv(tv_id) or {}
    eps = []
    for s in tv.get("seasons") or []:
        if (s.get("season_number") or 0) > 0:
            eps.extend((t.season(tv_id, s["season_number"]) or {}).get("episodes") or [])
    return tv, eps


def plan_show(t, tv_id, src_eps, synced, lang="ar-SA", canon=None, tmdb_eps=None):
    """Return (plans, skipped). Read-only against TMDB (API)."""
    canon = canon or {}
    if tmdb_eps is None:
        _, tmdb_eps = tmdb_regular_episodes(t, tv_id)
    regular = [e for e in src_eps if not matching.is_special(e)]
    regular.sort(key=lambda e: (e.get("air_date") or "", e.get("season_number") or 0, e.get("episode_number") or 0))
    plans, skipped, seen = [], 0, set()
    for e in regular:
        title, ov = usable_title(e.get("title")), usable_overview(e.get("description"))
        if not title and not ov:
            continue
        m, te = matching.match_episode(tmdb_eps, e.get("season_number"), e.get("episode_number"), e.get("air_date"), 2)
        if not m:
            log.info("no match: S%sE%s %s: %s", e.get("season_number"), e.get("episode_number"), e.get("air_date"), te)
            continue
        s, n = te["season_number"], te["episode_number"]
        key = "%s:%s:%s:%s" % (tv_id, s, n, lang)
        if key in seen:
            log.warning("two source episodes map to %s -> second one skipped", key)
            continue
        seen.add(key)
        rec = synced["episodes"].get(key) or {}
        if rec.get("status") in FINAL or rec.get("failures", 0) >= 3:
            skipped += 1
            continue
        f = fields_to_fill(existing_translation(t.episode_translations(tv_id, s, n), lang), title, ov)
        if not f:
            skipped += 1
            synced["episodes"][key] = {"status": "complete", "updated_at": now()}
            continue
        plans.append({"key": key, "s": s, "n": n, "fields": f, "method": m,
                      "canon": (canon.get(str(s)) or {}).get(str(n)),
                      "src": "S%sE%s" % (e.get("season_number"), e.get("episode_number"))})
    return plans, skipped


# ------------------------------------------------------------------ edit
class Stop(Exception):
    """Raised to stop the whole run cleanly (rate limit, login lost, deadline, errors)."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


class Editor:
    """Wraps a logged-in Playwright context; pacing = fixed pause AFTER each finished save."""

    def __init__(self, ctx, synced, lang="ar-SA", min_delay=3.0, max_delay=3.0, deadline=None,
                 on_save=None, max_episodes=0, synced_path=None):
        self.ctx, self.synced, self.lang = ctx, synced, lang
        self.synced_path = synced_path  # None -> state/synced.json (Crunchyroll); Netflix uses its own file
        self.min_delay, self.max_delay = min_delay, max(max_delay, min_delay)
        self.deadline, self.on_save, self.max_episodes = deadline, on_save, max_episodes
        self.rate_limited = False
        self.filled = self.failed = self.consecutive = self.attempted = 0
        ctx.on("response", self._on_resp)

    def _on_resp(self, r):
        if r.status == 429 and "themoviedb.org" in r.url:
            self.rate_limited = True

    def run(self, tv_id, plans):
        for p in plans:
            if self.deadline and time.time() > self.deadline:
                raise Stop("deadline")
            if self.max_episodes and self.attempted >= self.max_episodes:
                raise Stop("max_episodes")
            self.attempted += 1
            res = None
            for attempt in range(3):
                try:
                    res = tmdb_web.apply_edit(self.ctx, tv_id, p["s"], p["n"], p["fields"], self.lang, canon=p["canon"])
                    break
                except tmdb_web.NotLoggedIn:
                    raise Stop("login_lost")
                except Exception as e:  # noqa: BLE001
                    if self.rate_limited:
                        break
                    res = {"status": "failed", "error": repr(e)[:300]}
                    back = 20 * (2 ** attempt)
                    log.warning("S%sE%s attempt %d failed: %s -> retry in %ds", p["s"], p["n"], attempt + 1, repr(e)[:200], back)
                    if attempt < 2:
                        time.sleep(back)
            if self.rate_limited:
                raise Stop("rate_limited")
            rec = self.synced["episodes"].get(p["key"], {})
            if res and res.get("status") in FINAL:
                rec.update(res)
                rec.pop("error", None)
                rec["updated_at"] = now()
                self.filled += res["status"] == "filled"
                self.consecutive = 0
                log.info("SAVED S%sE%s (src %s) %s", p["s"], p["n"], p["src"], res)
            else:
                rec["failures"] = rec.get("failures", 0) + 1
                rec.update(status="failed", error=(res or {}).get("error"), updated_at=now())
                self.failed += 1
                self.consecutive += 1
                log.error("FAILED S%sE%s: %s", p["s"], p["n"], (res or {}).get("error"))
            self.synced["episodes"][p["key"]] = rec
            if self.synced_path:
                save_json(self.synced_path, self.synced)
            else:
                save_synced(self.synced)
            if self.on_save:
                self.on_save(p, rec)
            if self.consecutive >= 3:
                raise Stop("too_many_errors")
            time.sleep(random.uniform(self.min_delay, self.max_delay))  # pause after the finished save


def open_browser(pw, headless=True):
    exe = os.environ.get("CHROME_PATH") or None
    browser = pw.chromium.launch(headless=headless, executable_path=exe)
    ctx = browser.new_context(locale="en-US", viewport={"width": 1300, "height": 900},
                              user_agent=("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                                          "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"))
    return browser, ctx


def login_from_env(ctx):
    tmdb_web.login(ctx, os.environ.get("TMDB_USERNAME", ""), os.environ.get("TMDB_PASSWORD", ""))
