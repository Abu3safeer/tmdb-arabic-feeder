#!/usr/bin/env python3
"""Discover the whole Netflix TV catalog reachable without login and save state/netflix_catalog.json.

  python build_netflix_catalog.py [--workers 10] [--max-genre-pages 300]

Sources of Netflix title ids (deduplicated by Netflix show id):
  1. https://www.netflix.com/sitemap/index  (one entry per Netflix title, all genres, ~26k ids)
  2. public browse genre pages https://www.netflix.com/sa-en/browse/genre/<id> (JSON-LD ItemList),
     starting from the TV genre ids and following every genre link found (BFS)
  3. Wikidata (Netflix ID P1874 -> TMDB TV ID P4983), used for names + strongest TMDB link
Every id is then probed with the no-login GraphQL PreviewModalEpisodeSelector (ar-SA): only ids that
come back as a Show with at least one season are kept (movies / unavailable ids are dropped).
"""
import argparse
import json
import logging
import os
import re
import threading
import urllib.parse
import urllib.request
from collections import Counter, deque
from concurrent.futures import ThreadPoolExecutor

from _common import ROOT, setup_logging
from core.state import load_json, save_json
from core.engine import now
from sources.netflix import NetflixClient, season_list

log = logging.getLogger("sync")
CATALOG = os.path.join(ROOT, "state", "netflix_catalog.json")
TV_GENRES = ["83", "7424", "67879", "10673", "10375", "26146", "10105", "11714", "83059", "27346", "4366",
             "9833", "26009", "1372", "89811", "60951", "1191605", "12642", "64256", "52117", "72436",
             "10702", "4814", "2638104", "1819174", "72404", "89814", "11559", "25804", "10634", "6721"]
ITEM_RE = re.compile(r'"@type":"(TVSeries|Movie)","name":"((?:[^"\\]|\\.)*)","url":"https://www\.netflix\.com/(?:[a-z-]+/)?title/(\d+)"')
OG_TITLE = re.compile(r'property="og:title" content="(?:Watch )?([^"]*?)(?: \| Netflix(?: Official Site)?)?"')


def _unesc(s):
    try:
        return json.loads('"%s"' % s)
    except ValueError:
        return s


def crawl_genres(c, max_pages, workers):
    """BFS over public genre pages (English, sa-en). Returns {id: {"name_en", "genres"}} for TVSeries."""
    found, seen, lock = {}, set(), threading.Lock()
    queue = deque(TV_GENRES)

    def fetch(g):
        try:
            h = c.page("sa-en/browse/genre/%s" % g, "en-US,en;q=0.9")
        except Exception as e:  # noqa: BLE001
            log.warning("genre %s failed: %s", g, e)
            return g, [], []
        return g, ITEM_RE.findall(h), re.findall(r"/browse/genre/(\d+)", h)

    with ThreadPoolExecutor(workers) as ex:
        while queue and len(seen) < max_pages:
            batch = []
            while queue and len(seen) + len(batch) < max_pages:
                g = queue.popleft()
                if g not in seen and g not in batch:
                    batch.append(g)
            seen.update(batch)
            for g, items, links in ex.map(fetch, batch):
                with lock:
                    for typ, name, tid in items:
                        if typ == "TVSeries":
                            rec = found.setdefault(tid, {"name_en": _unesc(name), "genres": []})
                            if g not in rec["genres"]:
                                rec["genres"].append(g)
                    for l in links:
                        if l not in seen:
                            queue.append(l)
            log.info("genre pages: %d crawled, %d TV ids so far, %d queued", len(seen), len(found), len(queue))
    return found, sorted(seen)


def wikidata():
    q = """SELECT ?nf ?tv ?label WHERE { ?i wdt:P1874 ?nf . OPTIONAL { ?i wdt:P4983 ?tv . }
           OPTIONAL { ?i rdfs:label ?label FILTER(LANG(?label) = "en") } }"""
    url = "https://query.wikidata.org/sparql?format=json&query=" + urllib.parse.quote(q)
    req = urllib.request.Request(url, headers={"User-Agent": "tmdb-arabic-feeder/1.0 (github.com/Abu3safeer/tmdb-arabic-feeder)"})
    out = {}
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            rows = json.loads(r.read().decode())["results"]["bindings"]
    except Exception as e:  # noqa: BLE001
        log.warning("wikidata failed: %s", e)
        return out
    for b in rows:
        nf = b["nf"]["value"].strip()
        if not nf.isdigit():
            continue
        rec = out.setdefault(nf, {"tmdb_tv": [], "label": ""})
        tv = (b.get("tv") or {}).get("value", "")
        if tv.isdigit() and int(tv) not in rec["tmdb_tv"]:
            rec["tmdb_tv"].append(int(tv))
        if b.get("label") and not rec["label"]:
            rec["label"] = b["label"]["value"]
    return out


def og_title(c, tid):
    """English show name from the <head> of the public title page (first ~40 KB only)."""
    req = urllib.request.Request("https://www.netflix.com/sa-en/title/%s" % tid,
                                 headers={"User-Agent": "Mozilla/5.0", "Accept-Language": "en-US,en;q=0.9"})
    try:
        with c.opener.open(req, timeout=30) as r:
            head = r.read(60000).decode("utf-8", "replace")
    except Exception:  # noqa: BLE001
        return ""
    m = OG_TITLE.search(head)
    return _unesc(m.group(1)).strip() if m else ""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--workers", type=int, default=10)
    ap.add_argument("--max-genre-pages", type=int, default=300)
    ap.add_argument("--keep-known", action="store_true", help="never drop a show that an earlier refresh found")
    a = ap.parse_args()
    setup_logging()
    c = NetflixClient()
    c.warm()
    sm = re.findall(r"sitemap/title/(\d+)", c.page("sitemap/index"))
    log.info("sitemap: %d title ids", len(sm))
    genre_found, genre_pages = crawl_genres(c, a.max_genre_pages, max(4, a.workers // 2))
    wd = wikidata()
    log.info("wikidata: %d Netflix ids (%d with TMDB TV id)", len(wd), sum(1 for v in wd.values() if v["tmdb_tv"]))
    ids = sorted(set(sm) | set(genre_found) | set(wd), key=int)
    log.info("probing %d unique ids with GraphQL (ar-SA)", len(ids))
    kinds = Counter()

    def probe(tid):
        try:
            v = c.seasons(tid, "ar-SA")
        except Exception as e:  # noqa: BLE001
            return tid, "error", str(e)[:80]
        return tid, (v or {}).get("__typename") or "unavailable", season_list(v)

    shows = {}
    with ThreadPoolExecutor(a.workers) as ex:
        for n, (tid, kind, seasons) in enumerate(ex.map(probe, ids), 1):
            kinds[kind if kind != "Show" or seasons else "Show(no seasons)"] += 1
            if kind == "Show" and seasons:
                src = [k for k, ok in (("sitemap", tid in set(sm)), ("genre_pages", tid in genre_found), ("wikidata", tid in wd)) if ok]
                shows[tid] = {"show_id": tid, "name_en": (genre_found.get(tid) or {}).get("name_en") or (wd.get(tid) or {}).get("label") or "",
                              "genres": (genre_found.get(tid) or {}).get("genres", []), "sources": src,
                              "wikidata_tmdb_tv": (wd.get(tid) or {}).get("tmdb_tv", []),
                              "seasons": [{"video_id": s["videoId"], "title": s.get("title") or "",
                                           "episodes": ((s.get("episodes") or {}).get("totalCount") or 0)} for s in seasons]}
            if n % 2000 == 0:
                log.info("probed %d/%d: %s", n, len(ids), dict(kinds))
    log.info("probe done: %s", dict(kinds))
    nameless = [t for t, s in shows.items() if not s["name_en"]]
    log.info("fetching English names for %d shows from title-page <head>", len(nameless))
    with ThreadPoolExecutor(a.workers) as ex:
        for tid, name in zip(nameless, ex.map(lambda t: og_title(c, t), nameless)):
            shows[tid]["name_en"] = name
    sm_set = set(sm)
    for s in shows.values():
        s["episodes_total"] = sum(x["episodes"] for x in s["seasons"])
    if a.keep_known:
        for tid, s in (load_json(CATALOG, {}).get("shows") or {}).items():
            new = shows.setdefault(tid, s)
            new["name_en"] = new.get("name_en") or s.get("name_en") or ""
            new["wikidata_tmdb_tv"] = new.get("wikidata_tmdb_tv") or s.get("wikidata_tmdb_tv") or []
    data = {"generated_at": now(), "method": "netflix sitemap + genre pages + wikidata, verified with no-login GraphQL",
            "ids_probed": len(ids), "probe_kinds": dict(kinds), "sitemap_ids": len(sm_set),
            "genre_pages_crawled": len(genre_pages), "genre_tv_ids": len(genre_found),
            "wikidata_ids": len(wd), "count": len(shows),
            "episodes_total": sum(s["episodes_total"] for s in shows.values()),
            "shows": dict(sorted(shows.items(), key=lambda kv: int(kv[0])))}
    save_json(CATALOG, data)
    log.info("catalog: %d TV shows / %d episodes -> %s", len(shows), data["episodes_total"], CATALOG)


if __name__ == "__main__":
    main()
