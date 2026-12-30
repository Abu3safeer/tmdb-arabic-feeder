"""Fill TMDB episode translations through the logged-in persistent browser.

TMDB edit page for an episode (primary facts tab):
  https://www.themoviedb.org/tv/{tv}/season/{s}/episode/{e}/edit?active_nav_item=primary_facts
Translated fields carry the TMDB language code with '_' instead of '-':
  ar-SA -> <input id="ar_SA_name">  and  <textarea id="ar_SA_overview">,  save button id="submit".
Verified live (Dec 2026): an untranslated episode shows a generic "الحلقة N" in ar_SA_name
(not a real translation -> treated as empty), and a lock icon <span id="ar_SA_name_status"
class="glyphicons locked|unlocked locked_status"> marks locked fields.

Episodes have no separate "translations" tab: active_nav_item=translations renders the same
primary_facts_form (original_name, ar_SA_name, ar_SA_overview, air_date, episode_number_form,
screened, episode_type, canon_status, runtime, production_code).
Verified live on Black Clover (Dec 2026, episode change logs):
  * an EMPTY non-translation field that is posted turns NULL into "" (production_code - "")
    -> apply_edit omits (disables) empty non-translation inputs; that leaves them untouched.
  * a NON-EMPTY field that is omitted is DELETED by TMDB (runtime/name/overview vanished)
    -> non-empty fields are always re-posted with their current value (logged as no change).
  * canon_status: TMDB stores "canon" on ANY save of an episode whose canon_status is NULL,
    whether the field is posted, omitted or posted empty. This cannot be avoided through the
    web form (manual edits do the same). apply_edit therefore accepts an optional canon
    value (canon|mixed|filler|recap, e.g. from animefillerlist) and sets it when the page shows
    the default "canon"; a real non-canon value already on TMDB is never changed.
"""
import logging
import re
import unicodedata

log = logging.getLogger("sync")
POST_SUBMIT_WAIT = 2.5       # seconds; the all-language worker sets its own value
rate_limit_observer = None   # optional observer for the all-language worker's statistics


def observe_rate_limit(resp, status=None):
    if rate_limit_observer is None or resp is None:
        return
    try:
        if (resp.status if status is None else status) == 429:
            ra = resp.headers.get("retry-after")
            rate_limit_observer(int(ra) if isinstance(ra, str) and ra.isdigit() else None)
    except Exception:  # statistics must never interrupt editing
        log.debug("could not record rate-limit statistics", exc_info=True)

SITE = "https://www.themoviedb.org"
EDIT_URL = SITE + "/tv/{tv}/season/{s}/episode/{e}/edit?active_nav_item=primary_facts&language={lang}"
SHOW_EDIT_URL = SITE + "/tv/{tv}/edit?active_nav_item=translations&language={lang}"
MOVIE_EDIT_URL = SITE + "/movie/{movie}/edit?active_nav_item=primary_facts&language={lang}"  # movies have no "translations" tab (HTTP 404)
LOGIN_URL = SITE + "/login"


class NotLoggedIn(Exception):
    pass


class FieldsNotFound(Exception):
    """The edit page loaded but has no translation inputs for this episode (permanent for the episode)."""
    pass


class ShowTranslationMissing(Exception):
    """TMDB redirected the episode edit page to /translate/tv/<show> because the SHOW has no
    translation record in the requested language yet (e.g. no ar-SA at all, or only ar-AE).
    Not a problem of the episode itself."""
    pass


class RateLimited(Exception):
    """TMDB answered 429 or showed a Cloudflare / bot challenge page."""
    retry_after = 0  # seconds TMDB asked us to wait, when known


CHALLENGE_TITLES = ("just a moment", "attention required", "too many requests", "access denied")


def page_diag(page):
    """Short description of what the page really shows (for FieldsNotFound / debugging)."""
    bits = []
    try:
        bits.append("url=%s" % page.url)
        bits.append("title=%r" % (page.title() or "")[:80])
        for sel in ("h1", "h2", ".alert, .error, .flash, .notice, .callout"):
            loc = page.locator(sel)
            if loc.count():
                t = re.sub(r"\s+", " ", loc.first.inner_text(timeout=2000) or "").strip()
                if t:
                    bits.append("%s=%r" % (sel.split(",")[0], t[:120]))
        bits.append("forms=%s" % page.evaluate("() => Array.from(document.forms).map(f => f.id || f.action).slice(0,4)"))
    except Exception as e:  # noqa: BLE001
        bits.append("diag_error=%s" % repr(e)[:80])
    return " ".join(bits)



def _challenge_title(title):
    """True only for a Cloudflare / TMDB block page title.

    Episode edit pages put the episode name in the title, and some episode names
    contain the same words ("Just A Moment, Please", "Access Denied"). Those titles
    start with the show name, so a substring match would stop the worker by mistake.
    """
    t = " ".join((title or "").lower().split())
    if not t:
        return False
    for phrase in CHALLENGE_TITLES:
        if t == phrase or t.startswith(phrase + "...") or t.startswith(phrase + "…"):
            return True
        if t.startswith(phrase + "!") or t.startswith(phrase + " -") or t.startswith(phrase + " —") or t.startswith(phrase + " |"):
            return True
    return t.startswith("attention required")


def _check_response(page, resp):
    """Raise RateLimited / FieldsNotFound for HTTP answers that are not an edit form."""
    status = resp.status if resp is not None else 0
    title = ""
    try:
        title = (page.title() or "").lower()
    except Exception:  # noqa: BLE001
        pass
    if status == 429 or _challenge_title(title):
        observe_rate_limit(resp, status)
        raise RateLimited("HTTP %s %r" % (status, title[:60]))
    if status == 404:
        raise FieldsNotFound("HTTP 404 (episode edit page does not exist) %s" % page.url)
    if status >= 500:
        raise RuntimeError("TMDB HTTP %s on %s" % (status, page.url))


def edit_url(tv, s, e, lang="ar-SA"):
    return EDIT_URL.format(tv=tv, s=s, e=e, lang=lang)


_TRANSLATE_RE = re.compile(r"/translate/tv/(\d+)")
_TRANSLATE_ANY_RE = re.compile(r"/translate/(tv|movie)/(\d+)")


def translate_redirect_show(url):
    """Show id if url is TMDB's 'create the show translation' page (/translate/tv/<id>-<slug>), else None."""
    m = _TRANSLATE_RE.search(url or "")
    return m.group(1) if m else None


def translate_redirect(url):
    """(media_type, id) if url is TMDB's 'create translation' page (/translate/tv/<id> or /translate/movie/<id>), else None."""
    m = _TRANSLATE_ANY_RE.search(url or "")
    return (m.group(1), m.group(2)) if m else None


# (media_type, id, language) tuples whose missing translation was created during this process.
_created_show_translations = set()

_CREATE_JS = """async ([lang]) => {
  const btn = document.querySelector('button.translate[data-url]');
  if (!btn) return {ok: false, reason: 'create-translation button not found'};
  const r = await fetch(btn.getAttribute('data-url'), {
    method: 'POST', credentials: 'same-origin',
    headers: {'Content-Type': 'application/x-www-form-urlencoded; charset=UTF-8',
              'X-Requested-With': 'XMLHttpRequest', 'Accept': 'application/json'},
    body: new URLSearchParams({language: lang}).toString()});
  const text = await r.text();
  let data = null;
  try { data = JSON.parse(text); } catch (e) {}
  return {ok: r.ok && !!data && data.success !== false, status: r.status,
          redirect: data && data.redirect ? String(data.redirect) : null, body: text.slice(0, 200)};
}"""


def create_translation(page, media, item_id, lang="ar-SA"):
    """On TMDB's /translate/<tv|movie>/<id> page, press the site's own 'Create translation' action
    (POST <data-url> with language=<lang>). Creates an EMPTY translation record for <lang>;
    no title or overview is written. Returns the result dict; raises ShowTranslationMissing
    when it did not succeed."""
    key = (media, str(item_id), lang)
    if key in _created_show_translations:
        raise ShowTranslationMissing("%s %s: translation %s was already created but the edit page still redirects" % (media, item_id, lang))
    res = page.evaluate(_CREATE_JS, [lang])
    if not res or not res.get("ok"):
        raise ShowTranslationMissing("%s %s: could not create translation %s: %s" % (media, item_id, lang, res))
    _created_show_translations.add(key)
    log.info("   %s %s had no %s translation -> created an empty one (no title/overview written)", media, item_id, lang)
    page.wait_for_timeout(1500)
    return res


def create_show_translation(page, tv, lang="ar-SA"):
    """Backward-compatible wrapper for creating an empty TV show translation."""
    return create_translation(page, "tv", tv, lang)


def field_selectors(lang="ar-SA", media="tv"):
    base = lang.replace("-", "_")
    if media == "movie":
        # The movie edit form names the translated title <lang>_translated_title.
        return {"title": "#%s_translated_title" % base, "overview": "#%s_overview" % base}
    return {"name": "#%s_name" % base, "overview": "#%s_overview" % base}


# TMDB pre-fills an untranslated episode name with a generic "Episode N" in the
# page language (e.g. "الحلقة 149") although the API translation is empty.
PLACEHOLDER_RE = re.compile(r"^\s*(?:الحلقة|حلقة|episode|ep\.?)\s*[0-9\u0660-\u0669]+\s*$", re.I)


def is_placeholder(text):
    from .langs import episode_word
    return bool(PLACEHOLDER_RE.match(text or "")) or bool(episode_word(text))


def _field_locked(page, sel):
    """TMDB shows a lock icon (#<field>_status.locked) on fields an editor locked."""
    try:
        st = page.locator(sel + "_status")
        if st.count():
            cls = (st.first.get_attribute("class") or "").split()
            return "locked" in cls and "unlocked" not in cls
    except Exception:  # noqa: BLE001
        pass
    return False


def _norm(t):
    return re.sub(r"\s+", " ", unicodedata.normalize("NFC", t or "")).strip()


def _on_login_page(page):
    if "/login" in page.url:
        return True
    try:
        return page.locator("#auth_username").count() > 0
    except Exception:  # noqa: BLE001
        return False


def dismiss_cookies(page):
    for sel in ("#onetrust-accept-btn-handler", ".onetrust-close-btn-handler"):
        try:
            loc = page.locator(sel)
            if loc.count() and loc.first.is_visible():
                loc.first.click(timeout=2000)
                page.wait_for_timeout(500)
                return
        except Exception:  # noqa: BLE001
            pass


def check_logged_in(context):
    page = context.new_page()
    try:
        page.goto(SITE + "/settings/account", wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(1500)
        return not _on_login_page(page)
    finally:
        page.close()


def _read_fields(page, sels):
    vals = {}
    for k, sel in sels.items():
        loc = page.locator(sel)
        vals[k] = loc.first.input_value() if loc.count() else None
    return vals


def apply_edit(context, tv, s, e, fields, lang="ar-SA", force=False, canon=None):
    """Fill only the requested empty fields. Returns dict(status=filled|complete|locked, filled=[...]).
    canon: optional canon_status to store when TMDB has none (see module doc)."""
    return _apply_at(context, tv, edit_url(tv, s, e, lang), fields, lang, force, canon)


def apply_show_edit(context, tv, fields, lang):
    """Same rules for the show's own title / overview in one language."""
    return _apply_at(context, tv, SHOW_EDIT_URL.format(tv=tv, lang=lang), fields, lang, placeholders=False)


def apply_movie_edit(context, movie, fields, lang):
    """Same no-overwrite rules for a movie's title / overview in one language."""
    return _apply_at(context, movie, MOVIE_EDIT_URL.format(movie=movie, lang=lang), fields, lang, placeholders=False, media="movie")


def replace_own_text(context, tv, s, e, field, written, correct, lang):
    """Repair one field this feeder wrote. Only when the live text is still exactly what it wrote."""
    return _apply_at(context, tv, edit_url(tv, s, e, lang), {field: correct}, lang, replace={field: written})


def _resolve_movie_selectors(page, lang):
    """TMDB movie translation pages use #<base>_title and #<base>_overview (fall back to _name if needed)."""
    base = lang.replace("-", "_")
    title_sel = "#%s_translated_title" % base
    if not page.locator(title_sel).count():
        for alt in ("#%s_title" % base, "#%s_name" % base):
            if page.locator(alt).count():
                title_sel = alt
                break
    return {"title": title_sel, "overview": "#%s_overview" % base}


def _apply_at(context, tv, url, fields, lang, force=False, canon=None, placeholders=True, replace=None, media="tv"):
    sels = field_selectors(lang, media=media)
    wait_sel = sels["name"] if media != "movie" else "%s, #%s_name, %s" % (sels["title"], lang.replace("-", "_"), sels["overview"])
    page = context.new_page()
    try:
        resp = page.goto(url, wait_until="domcontentloaded", timeout=60000)
        if _on_login_page(page):
            raise NotLoggedIn()
        _check_response(page, resp)
        dismiss_cookies(page)
        created = False
        for _round in range(2):
            try:
                if translate_redirect(page.url):
                    raise ShowTranslationMissing("redirected to " + page.url)  # no need to wait for the field
                page.wait_for_selector(wait_sel, state="attached", timeout=25000)
                if media == "movie":
                    sels = _resolve_movie_selectors(page, lang)
                break
            except Exception:  # noqa: BLE001
                if _on_login_page(page):
                    raise NotLoggedIn()
                _check_response(page, None)
                redir = translate_redirect(page.url)
                if redir and not created:
                    # No <lang> translation yet: TMDB redirects to /translate/<tv|movie>/<id>.
                    # Create the empty translation record, then open the edit page again.
                    create_translation(page, redir[0], tv, lang)
                    created = True
                    resp = page.goto(url, wait_until="domcontentloaded", timeout=60000)
                    if _on_login_page(page):
                        raise NotLoggedIn()
                    _check_response(page, resp)
                    dismiss_cookies(page)
                    continue
                if redir:
                    raise ShowTranslationMissing("%s :: %s" % (url, page_diag(page)))
                raise FieldsNotFound("%s :: %s" % (url, page_diag(page)))

        to_fill, locked = {}, []
        for k, value in fields.items():
            loc = page.locator(sels[k]).first
            if loc.is_disabled() or loc.get_attribute("readonly") is not None or _field_locked(page, sels[k]):
                locked.append(k)
                continue
            current = (loc.input_value() or "").strip()
            if replace is not None:
                if current != replace[k]:
                    log.info("   TMDB %s %s is no longer the text we wrote -> not touched", lang, k)
                    continue
                to_fill[k] = value
                continue
            if placeholders and is_placeholder(current):
                current = ""  # generic "الحلقة N" filler, not a real translation
            if current and not force:
                log.info("   TMDB page already has %s %s -> not touched", lang, k)
                continue
            to_fill[k] = value
        if not to_fill:
            return {"status": "locked" if locked else "complete", "filled": [], "locked": locked}

        for k, value in to_fill.items():
            loc = page.locator(sels[k]).first
            loc.scroll_into_view_if_needed()
            loc.click()
            loc.fill("")
            loc.fill(value)
            page.wait_for_timeout(400)

        omitted = _omit_empty_fields(page, lang)
        log.debug("   omitted from POST: %s", omitted)
        canon_set = _apply_canon(page, canon)
        submit = page.locator("#submit")
        if not submit.count():
            submit = page.locator("button[type=submit], input[type=submit]")
        submit.first.click()
        try:
            page.wait_for_load_state("networkidle", timeout=30000)
        except Exception:  # noqa: BLE001
            pass
        page.wait_for_timeout(POST_SUBMIT_WAIT * 1000)

        # verify: reload the edit page and read the fields back
        resp = page.goto(url, wait_until="domcontentloaded", timeout=60000)
        if _on_login_page(page):
            raise NotLoggedIn()
        _check_response(page, resp)
        page.wait_for_selector(wait_sel, state="attached", timeout=25000)
        if media == "movie":
            sels = _resolve_movie_selectors(page, lang)
        after = _read_fields(page, sels)
        bad = [k for k, v in to_fill.items() if _norm(after.get(k)) != _norm(v)]
        if bad:
            raise RuntimeError("save not confirmed for: %s" % ",".join(bad))
        res = {"status": "filled", "filled": list(to_fill), "locked": locked}
        if canon_set:
            res["canon_status"] = canon_set
        return res
    finally:
        _safe_close(page)


def _safe_close(page):
    try:
        page.close()
    except Exception:  # noqa: BLE001
        pass


_OMIT_JS = """(keep) => {
  let f = document.querySelector('#primary_facts_form');
  if (!f) {
    for (const k of keep) {
      const inp = document.getElementById(k);
      if (inp && inp.form) { f = inp.form; break; }
    }
  }
  if (!f) return null;
  const omitted = [];
  for (const el of f.elements) {
    if (!el.name || el.disabled || keep.includes(el.name)) continue;
    if (el.type === 'submit' || el.type === 'button' || el.tagName === 'SELECT') continue;
    if (String(el.value || '').trim() === '') { el.disabled = true; omitted.push(el.name); }
  }
  return omitted;
}"""


def _omit_empty_fields(page, lang="ar-SA"):
    """Do not POST empty non-translation inputs (posting "" would replace NULL with "")."""
    base = lang.replace("-", "_")
    keep = ["authenticity_token", "utf8", "_method", base + "_name", base + "_title", base + "_translated_title", base + "_overview"]
    omitted = page.evaluate(_OMIT_JS, keep)
    if omitted is None:
        raise FieldsNotFound("primary_facts_form")
    return omitted


CANON_VALUES = ("canon", "mixed", "filler", "recap")


def _apply_canon(page, canon):
    """Set canon_status only when TMDB shows the default 'canon' and we know better."""
    if not canon or canon not in CANON_VALUES:
        return None
    cur = page.evaluate("() => { const s = document.querySelector('#canon_status'); return s ? s.value : null; }")
    if cur is None or cur != "canon" or canon == "canon":
        return None
    page.evaluate("""(v) => { const s = document.querySelector('#canon_status'); s.value = v;
      try { $('#canon_status').data('kendoDropDownList').value(v); } catch (err) {} }""", canon)
    return canon


def set_canon_status(context, tv, s, e, value):
    """Change only canon_status; non-empty fields are re-posted unchanged (omitting them deletes them)."""
    url = SITE + "/tv/%s/season/%s/episode/%s/edit?active_nav_item=primary_facts" % (tv, s, e)
    page = context.new_page()
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=60000)
        if _on_login_page(page):
            raise NotLoggedIn()
        dismiss_cookies(page)
        page.wait_for_selector("#canon_status", state="attached", timeout=25000)
        page.wait_for_timeout(1500)
        page.evaluate("""(v) => {
          const f = document.querySelector('#primary_facts_form');
          for (const el of f.elements) {
            if (!el.name || el.tagName === 'SELECT' || el.type === 'submit') continue;
            if (String(el.value || '').trim() === '') el.disabled = true;  // omit empty only
          }
          const sel = document.querySelector('#canon_status');
          sel.value = v;
          try { $('#canon_status').data('kendoDropDownList').value(v); } catch (err) {}
        }""", value)
        page.locator("#submit").first.click()
        try:
            page.wait_for_load_state("networkidle", timeout=30000)
        except Exception:  # noqa: BLE001
            pass
        page.wait_for_timeout(2500)
        page.goto(url, wait_until="domcontentloaded", timeout=60000)
        page.wait_for_selector("#canon_status", state="attached", timeout=25000)
        got = page.evaluate("() => document.querySelector('#canon_status').value")
        return got
    finally:
        page.close()


class LoginFailed(Exception):
    pass


def login(context, username, password, timeout_ms=60000):
    """Log into TMDB with the account form (works headless). Raises LoginFailed.
    The password is only typed into the form; it is never logged."""
    if not username or not password:
        raise LoginFailed("TMDB_USERNAME / TMDB_PASSWORD not set")
    page = context.new_page()
    try:
        resp = page.goto(LOGIN_URL, wait_until="domcontentloaded", timeout=timeout_ms)
        if resp is not None and resp.status == 429:
            observe_rate_limit(resp)
            err = RateLimited("HTTP 429 on the login page")
            ra = str(resp.headers.get("retry-after") or "")
            err.retry_after = int(ra) if ra.isdigit() else 0
            raise err
        page.wait_for_timeout(2500)
        dismiss_cookies(page)
        if not _on_login_page(page):
            return True  # already logged in
        if page.locator("iframe[src*='challenges.cloudflare'], iframe[src*='captcha'], #challenge-form").count():
            raise LoginFailed("captcha / bot challenge on the TMDB login page")
        page.locator("#auth_username:visible").first.fill(username)
        pw = page.locator("#auth_password:visible").first
        pw.fill(password)
        pw.press("Enter")
        try:
            page.wait_for_load_state("domcontentloaded", timeout=timeout_ms)
        except Exception:  # noqa: BLE001
            pass
        page.wait_for_timeout(5000)
        if _on_login_page(page):
            errs = []
            try:
                errs = [t.strip() for t in page.locator(".error, .alert, [class*=error]").all_inner_texts() if t.strip()][:3]
            except Exception:  # noqa: BLE001
                pass
            raise LoginFailed("still on login page after submit %s" % (errs or ""))
    finally:
        page.close()
    if not check_logged_in(context):
        raise LoginFailed("account page redirected to login after submit")
    return True
