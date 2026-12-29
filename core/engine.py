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


BROWSER_DEAD = ("target closed", "has been closed", "browser closed", "connection closed", "crashed",
                "target page, context or browser")
RATE_BACKOFF = (30, 60, 120)
MAX_INLINE_WAIT = 300


class BrowserSession:
    """Owns the Playwright browser + logged-in context and can re-login / recycle it."""

    def __init__(self, pw, headless=True):
        self.pw, self.headless = pw, headless
        self.browser = self.ctx = None
        self.generation = 0
        self.retry_after = 0  # seconds TMDB asked for when it answered 429 on the login page

    def start(self):
        self.browser, self.ctx = open_browser(self.pw, self.headless)
        self.ctx.set_default_timeout(45000)
        self.ctx.set_default_navigation_timeout(60000)
        login_from_env(self.ctx)
        self.generation += 1
        return self

    def close(self):
        for obj in (self.ctx, self.browser):
            try:
                if obj is not None:
                    obj.close()
            except Exception:  # noqa: BLE001
                pass
        self.browser = self.ctx = None

    def relogin(self):
        log.warning("TMDB session lost -> logging in again")
        try:
            login_from_env(self.ctx)
            return
        except tmdb_web.RateLimited as e:
            self.retry_after = max(self.retry_after, e.retry_after)
            raise Stop("rate_limited") from e
        except Exception as e:  # noqa: BLE001
            log.warning("re-login in the same context failed (%s) -> new browser", repr(e)[:150])
        self.recycle("re-login")

    def recycle(self, reason):
        log.info("recycling browser context (%s)", reason)
        self.close()
        last = None
        for wait in (0, 30, 90):
            time.sleep(wait)
            try:
                return self.start()
            except Exception as e:  # noqa: BLE001
                last = e
                log.warning("browser restart / login failed: %s", repr(e)[:200])
                self.close()
                if isinstance(e, tmdb_web.RateLimited):  # wait as asked instead of trying again
                    self.retry_after = max(self.retry_after, e.retry_after)
                    raise Stop("rate_limited") from e
        raise Stop("login_lost") from last


class Editor:
    """Writes the planned episodes, one at a time, with self-healing:

    * state is written to disk (atomic) after EVERY episode;
    * an episode whose Arabic title+overview are already on TMDB (API check) is marked complete without
      opening the browser (fast resume after a lost checkpoint);
    * NotLoggedIn -> re-login (no abort); browser crash / 3 consecutive errors -> new browser context;
      periodic context recycle every recycle_every episodes;
    * 429 / Cloudflare challenge -> polite backoff 30 s, 60 s, 120 s (stop only if it persists);
    * FieldsNotFound (edit page has no translation inputs) is permanent for that episode -> marked
      failed x3 and skipped forever; 3 failures in a row inside one show -> rest of that show skipped,
      the queue goes on (one broken show can no longer stop the whole run).
    """

    def __init__(self, ctx, synced, lang="ar-SA", min_delay=3.0, max_delay=3.0, deadline=None,
                 on_save=None, max_episodes=0, synced_path=None, session=None, api=None,
                 recycle_every=60, max_consecutive=6, state_writer=None):
        self._ctx, self.session, self.api = ctx, session, api
        self.state_writer = state_writer  # shard workers: save only into their own shard file
        self.synced, self.lang = synced, lang
        self.synced_path = synced_path  # None -> state/synced.json (Crunchyroll); Netflix uses its own file
        self.min_delay, self.max_delay = min_delay, max(max_delay, min_delay)
        self.deadline, self.on_save, self.max_episodes = deadline, on_save, max_episodes
        self.recycle_every, self.max_consecutive = recycle_every, max_consecutive
        self.rate_limited = False
        self.retry_after = 0  # seconds TMDB asked us to wait (Retry-After of the last 429)
        self.rate_strikes = 0
        self.filled = self.failed = self.consecutive = self.attempted = self.skipped_api = 0
        self.since_recycle = 0
        self.last_progress = time.time()
        self._hooked = None
        self._hook()

    @property
    def ctx(self):
        return self.session.ctx if self.session else self._ctx

    def _hook(self):
        c = self.ctx
        if c is not None and c is not self._hooked:
            c.on("response", self._on_resp)
            self._hooked = c

    def _on_resp(self, r):
        if r.status == 429 and "themoviedb.org" in r.url:
            tmdb_web.observe_rate_limit(r)
            self.rate_limited = True
            ra = str(r.headers.get("retry-after") or "")
            self.retry_after = max(self.retry_after, int(ra) if ra.isdigit() else 0)

    def _sleep(self, secs):
        time.sleep(secs)

    def _recycle(self, reason):
        if self.session:
            self.session.recycle(reason)
            self._hook()
        self.since_recycle = 0

    def _relogin(self):
        if not self.session:
            raise Stop("login_lost")
        self.session.relogin()
        self._hook()

    def _rate_backoff(self):
        self.rate_limited = False
        if self.rate_strikes >= len(RATE_BACKOFF) or self.retry_after > MAX_INLINE_WAIT:
            raise Stop("rate_limited")  # a long Retry-After is respected by the caller, not retried here
        wait = max(RATE_BACKOFF[self.rate_strikes], self.retry_after)
        self.retry_after = 0
        self.rate_strikes += 1
        log.warning("TMDB rate limit / challenge -> pausing %ds (strike %d/%d)", wait, self.rate_strikes, len(RATE_BACKOFF))
        self._sleep(wait)

    def _already_on_tmdb(self, tv_id, p):
        if not self.api:
            return False
        try:
            existing = existing_translation(self.api.episode_translations(tv_id, p["s"], p["n"]), self.lang)
        except Exception as e:  # noqa: BLE001
            log.debug("API pre-check failed (ignored): %s", e)
            return False
        return not fields_to_fill(existing, p["fields"].get("name", ""), p["fields"].get("overview", ""))

    def _apply(self, tv_id, p):
        return tmdb_web.apply_edit(self.ctx, tv_id, p["s"], p["n"], p["fields"], self.lang, canon=p.get("canon"))

    def _edit(self, tv_id, p):
        """Returns (result_dict | None, error, permanent)."""
        err, relogins, attempt = None, 0, 0
        while attempt < 3:
            if self.rate_limited:
                self._rate_backoff()
            try:
                res = self._apply(tv_id, p)
                if self.rate_limited:  # saved, but TMDB started answering 429 -> slow down before the next one
                    self._rate_backoff()
                else:
                    self.rate_strikes = 0
                return res, None, False
            except tmdb_web.NotLoggedIn:
                relogins += 1
                if relogins > 2:
                    raise Stop("login_lost")
                self._relogin()
                continue  # a re-login does not use up an attempt
            except tmdb_web.RateLimited as e:
                self.rate_limited = True
                err = e
                continue  # backoff happens at the top of the loop; Stop after 3 strikes
            except tmdb_web.FieldsNotFound as e:
                err = e
                attempt += 1
                log.warning("S%sE%s attempt %d: edit form not found: %s", p["s"], p["n"], attempt, repr(e)[:400])
                if attempt >= 2:
                    return None, err, True
                self._sleep(5)
            except Stop:
                raise
            except Exception as e:  # noqa: BLE001  (Playwright timeout, save not confirmed, ...)
                err = e
                attempt += 1
                msg = repr(e).lower()
                log.warning("S%sE%s attempt %d failed: %s", p["s"], p["n"], attempt, repr(e)[:300])
                if any(k in msg for k in BROWSER_DEAD):
                    self._recycle("browser died")
                if attempt < 3:
                    self._sleep(10 * attempt)
        return None, err, False

    def run(self, tv_id, plans):
        show_fails = 0
        for p in plans:
            if self.deadline and time.time() > self.deadline:
                raise Stop("deadline")
            if self.max_episodes and self.attempted >= self.max_episodes:
                raise Stop("max_episodes")
            if self.session and self.recycle_every and self.since_recycle >= self.recycle_every:
                self._recycle("periodic, every %d episodes" % self.recycle_every)
            self.attempted += 1
            rec = self.synced["episodes"].get(p["key"], {})
            pause = True
            if self._already_on_tmdb(tv_id, p):
                res, err, permanent, pause = {"status": "complete", "filled": [], "via": "api"}, None, False, False
                self.skipped_api += 1
            else:
                self.since_recycle += 1
                res, err, permanent = self._edit(tv_id, p)
            if res and res.get("status") in FINAL:
                rec.update(res)
                rec.pop("error", None)
                rec["updated_at"] = now()
                self.filled += res["status"] == "filled"
                self.consecutive = show_fails = 0
                log.info("%s S%sE%s (src %s) %s", "SAVED" if res["status"] == "filled" else "SKIP",
                         p["s"], p["n"], p.get("src"), res)
            else:
                rec["failures"] = 3 if permanent else rec.get("failures", 0) + 1
                rec.update(status="failed", error=repr(err)[:500] if err else None, updated_at=now())
                if permanent:
                    rec["permanent"] = True
                self.failed += 1
                show_fails += 1
                if not permanent:
                    self.consecutive += 1
                log.error("FAILED S%sE%s%s: %s", p["s"], p["n"], " (permanent, skipped from now on)" if permanent else "",
                          repr(err)[:300])
            self.synced["episodes"][p["key"]] = rec
            if self.state_writer:
                self.state_writer(self.synced)
            elif self.synced_path:
                save_json(self.synced_path, self.synced)
            else:
                save_synced(self.synced)
            self.last_progress = time.time()
            if self.on_save:
                self.on_save(p, rec)
            if self.consecutive >= self.max_consecutive:
                raise Stop("too_many_errors")
            if self.consecutive and self.consecutive % 3 == 0:
                self._recycle("%d errors in a row" % self.consecutive)
            if show_fails >= 3:
                log.error("3 failures in a row in tv %s -> skipping the rest of this show for this run", tv_id)
                return
            if pause:
                time.sleep(random.uniform(self.min_delay, self.max_delay))  # pause after the finished save


def start_watchdog(editor_ref, on_hang, limit_s=900):
    """Daemon thread: if no episode finished for limit_s seconds (hung Playwright call), call on_hang()
    (which commits state and exits the process) so a hang can never eat a whole run."""
    import threading

    def loop():
        while True:
            time.sleep(30)
            ed = editor_ref()
            if ed is not None and time.time() - ed.last_progress > limit_s:
                log.error("WATCHDOG: no progress for %ds -> saving state and exiting", limit_s)
                try:
                    on_hang()
                finally:
                    os._exit(4)

    t = threading.Thread(target=loop, daemon=True, name="hang-watchdog")
    t.start()
    return t


def open_browser(pw, headless=True):
    exe = os.environ.get("CHROME_PATH") or None
    browser = pw.chromium.launch(headless=headless, executable_path=exe)
    ctx = browser.new_context(locale="en-US", viewport={"width": 1300, "height": 900},
                              user_agent=("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                                          "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"))
    return browser, ctx


def login_from_env(ctx):
    tmdb_web.login(ctx, os.environ.get("TMDB_USERNAME", ""), os.environ.get("TMDB_PASSWORD", ""))
