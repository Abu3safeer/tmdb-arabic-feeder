#!/usr/bin/env python3
"""Fix 4 episodes whose Arabic-language TITLE field holds English text (overview was saved in Arabic).
Replaces the title ONLY if the live title has no Arabic letters. Never touches the overview.
If the title field is empty, writes the Crunchyroll Arabic title. If it already has Arabic, leaves it.
  python fix_partial_titles.py [--dry-run]
"""
import argparse, json, re, sys, logging
from playwright.sync_api import sync_playwright
from core import tmdb_web
from core.engine import open_browser, login_from_env

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
log = logging.getLogger("fix")
ARABIC = re.compile(r"[\u0600-\u06FF]")
TARGETS = [
    (238846, 1, 3, "لولو... هذا هو اسمها"),
    (238846, 1, 4, "إيسامي، يبدو أنّ لا يزال عليك تعلم الكثير عن الناس."),
    (236142, 1, 1, "الإصدار 1: أكثر من صادم! تحوّل تارو!"),
    (236142, 1, 2, "الإصدار 2: لحظة! لَم تعمل هنا؟"),
]

def fix_one(ctx, tv, s, e, ar_title, dry):
    url = tmdb_web.edit_url(tv, s, e, "ar-SA")
    sels = tmdb_web.field_selectors("ar-SA")
    page = ctx.new_page()
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=60000)
        if tmdb_web._on_login_page(page):
            raise tmdb_web.NotLoggedIn()
        tmdb_web.dismiss_cookies(page)
        page.wait_for_selector(sels["name"], state="attached", timeout=25000)
        before = tmdb_web._read_fields(page, sels)
        cur = (before.get("name") or "").strip()
        ov = before.get("overview") or ""
        log.info("tv %s S%sE%s BEFORE name=%r overview_has_arabic=%s", tv, s, e, cur, bool(ARABIC.search(ov)))
        if ARABIC.search(cur):
            return {"tv": tv, "s": s, "e": e, "result": "skipped_title_already_arabic", "before": cur}
        loc = page.locator(sels["name"]).first
        if loc.is_disabled() or loc.get_attribute("readonly") is not None or tmdb_web._field_locked(page, sels["name"]):
            return {"tv": tv, "s": s, "e": e, "result": "locked", "before": cur}
        if dry:
            return {"tv": tv, "s": s, "e": e, "result": "would_replace", "before": cur, "new": ar_title}
        loc.scroll_into_view_if_needed(); loc.click(); loc.fill(""); loc.fill(ar_title)
        page.wait_for_timeout(400)
        tmdb_web._omit_empty_fields(page, "ar-SA")
        submit = page.locator("#submit")
        if not submit.count():
            submit = page.locator("button[type=submit], input[type=submit]")
        submit.first.click()
        try:
            page.wait_for_load_state("networkidle", timeout=30000)
        except Exception:
            pass
        page.wait_for_timeout(2500)
        page.goto(url, wait_until="domcontentloaded", timeout=60000)
        page.wait_for_selector(sels["name"], state="attached", timeout=25000)
        after = tmdb_web._read_fields(page, sels)
        ok = tmdb_web._norm(after.get("name")) == tmdb_web._norm(ar_title)
        ov_same = tmdb_web._norm(after.get("overview")) == tmdb_web._norm(ov)
        log.info("tv %s S%sE%s AFTER name=%r overview_unchanged=%s", tv, s, e, after.get("name"), ov_same)
        return {"tv": tv, "s": s, "e": e, "result": "replaced" if ok else "not_confirmed", "before": cur,
                "after": after.get("name"), "overview_unchanged": ov_same}
    finally:
        page.close()

def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    res = []
    with sync_playwright() as pw:
        browser, ctx = open_browser(pw)
        login_from_env(ctx)
        log.info("TMDB login OK")
        for tv, s, e, t in TARGETS:
            try:
                res.append(fix_one(ctx, tv, s, e, t, a.dry_run))
            except Exception as ex:
                res.append({"tv": tv, "s": s, "e": e, "result": "error", "error": repr(ex)[:300]})
            log.info("RESULT %s", res[-1])
        browser.close()
    with open("state/cr_partial_titles_fix.json", "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=1)
    print(json.dumps(res, ensure_ascii=False))

if __name__ == "__main__":
    main()
