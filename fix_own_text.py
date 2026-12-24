#!/usr/bin/env python3
"""Repair texts this feeder itself wrote wrong, listed in data/own_text_corrections.json.

Each entry holds the exact text that was written. The live edit form is read first, and the field is
changed only when it still holds exactly that text; anything somebody edited meanwhile stays."""
import json
import logging
import os
import time

from playwright.sync_api import sync_playwright

from _common import ROOT, setup_logging
from core import tmdb_web
from core.engine import login_from_env, open_browser

log = logging.getLogger("sync")


def main():
    setup_logging()
    with open(os.path.join(ROOT, "data", "own_text_corrections.json"), encoding="utf-8") as f:
        items = json.load(f)
    bad = 0
    with sync_playwright() as pw:
        browser, ctx = open_browser(pw)
        login_from_env(ctx)
        for x in items:
            where = "%s S%sE%s %s %s" % (x["show"], x["season"], x["episode"], x["language"], x["field"])
            try:
                r = tmdb_web.replace_own_text(ctx, int(x["tv"]), int(x["season"]), int(x["episode"]), x["field"],
                                              x["written"], x["correct"], x["language"])
                log.info("CORRECTION %s: %s", where, "corrected" if r["filled"] else "not touched (%s)" % r["status"])
            except tmdb_web.RateLimited:
                raise
            except Exception as e:  # noqa: BLE001
                bad += 1
                log.error("CORRECTION %s: failed %s", where, repr(e)[:300])
            time.sleep(3)
        browser.close()
    raise SystemExit(1 if bad else 0)


if __name__ == "__main__":
    main()
