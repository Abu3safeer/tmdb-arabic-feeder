"""Shahid artwork index (https://github.com/hfip/Shahid-artwork-index, data/shahid.sqlite.gz): a second copy of
Shahid's own Arabic and English text, joined to Watcher-Data by Shahid's native numeric ids.

Rules (see that repository's AGENTS.md):
  * only titles and episodes with available = 1 (removed ones stay in the database as history);
  * SERIES and PROGRAM are both TV shows;
  * episode titles are often made by the indexer ("الحلقة 5", "حلقة") or are composite labels
    ("{show} موسم 1 حلقة 5", "{show} الحلقة 5", "{show} الموسم 1 كليب 5"). Such labels are never text.

Watcher-Data stays the main source: the index only fills a title or description that Watcher-Data does not have,
and adds Shahid series/programs that Watcher-Data does not list at all. Episodes are joined by episode id; episodes
that Watcher-Data does not list are not added, because their place in the season is not known.
The index has no season descriptions.
"""
import gzip
import html
import hashlib
import os
import re
import sqlite3
from collections import Counter, defaultdict

from . import watcher as wr

# Since Dec 28, 2026 the database is published as a release asset, not in data/.
SOURCES = ("https://github.com/hfip/Shahid-artwork-index/releases/latest/download/shahid.sqlite.gz",
           "https://raw.githubusercontent.com/hfip/Shahid-artwork-index/main/data/shahid.sqlite.gz")
_N = r"[\d\u0660-\u0669]+"
# "{show} موسم 1 حلقة 5", "موسم 2025/26 حلقة 7", "{show} الموسم 2022-2023 الحلقة 125"
COMPOSITE = re.compile(r"(?:ال)?موسم\s*%s(?:\s*[-/]\s*%s)?\s*[:\-–]?\s*(?:ال)?حلقة\s*%s" % (_N, _N, _N))
# a label that ends with the episode number: "{show} الحلقة 7", "{show} الموسم 1 كليب 5", "صدى الملاعب موسم 2024 حلق169"
ENDS_NUMBERED = re.compile(r"(?:(?:ال)?حلقة|(?:ال)?حلقه|حلق|كليب|مقتطفات|episode|ep\.?)\s*#?\s*%s\s*(?:sub)?\s*$" % _N, re.I)
STARTS_NUMBERED = re.compile(r"^(?:ال)?موسم\s*%s\s*(?:ال)?حلقة\s*%s" % (_N, _N))
DATE = re.compile(r"^\s*\d{1,4}\s*[-/.]\s*\d{1,2}\s*[-/.]\s*\d{1,4}\s*$")
BARE = re.compile(r"^(?:(?:ال)?حلقة|(?:ال)?حلقه|الأخيرة|الاخيرة|finale|final|unknown|n/?a|tba)$", re.I)
TAG = re.compile(r"<[^>]+>")


def plain(text):
    """Index text without HTML markup (some Shahid texts carry <p>, &quot; and &nbsp;)."""
    t = str(text or "")
    if "<" in t or "&" in t:
        t = html.unescape(TAG.sub(" ", html.unescape(t)))
    return t.strip()


def label(text):
    """True when an episode title is only a generated or composite label, not a title of its own."""
    t = str(text or "").strip()
    return bool(t) and bool(COMPOSITE.search(t) or ENDS_NUMBERED.search(t) or STARTS_NUMBERED.search(t) or DATE.match(t) or BARE.match(t))


def download(work_dir):
    """The decompressed database, or '' when it cannot be read (the build then goes on without it)."""
    import requests
    os.makedirs(work_dir, exist_ok=True)
    path = os.path.join(work_dir, "shahid-index.sqlite")
    try:
        data = None
        for url in SOURCES:
            try:
                r = requests.get(url, timeout=300)
                r.raise_for_status()
                data = gzip.decompress(r.content)
                break
            except Exception:  # noqa: BLE001
                continue
        if data is None:
            raise OSError("the Shahid artwork index could not be downloaded")
        with open(path + ".tmp", "wb") as f:
            f.write(data)
        os.replace(path + ".tmp", path)
    except Exception:  # noqa: BLE001
        if not os.path.exists(path):
            return ""
    return path


FIELDS = ("id", "type", "title_ar", "title_en", "description_ar", "description_en", "year", "dialect")
EP_FIELDS = ("id", "title_id", "season_id", "season_number", "n", "title_ar", "title_en", "description_ar", "description_en", "release_date", "duration")


def read(path):
    """{titles: {id: row}, episodes: {title id: [rows]}, people: {title id: {role: [names]}}, movies: count}."""
    db = sqlite3.connect("file:%s?mode=ro" % path, uri=True)
    titles = {}
    for r in db.execute("select id, type, title_ar, title_en, description_ar, description_en, year, dialect_ar from titles "
                        "where available = 1 and type in ('SERIES', 'PROGRAM')"):
        titles[str(r[0])] = dict(zip(FIELDS, [r[0], r[1]] + [plain(x) for x in r[2:6]] + [r[6], r[7]]))
    episodes = defaultdict(list)
    for r in db.execute("select e.id, e.title_id, e.season_id, e.season_number, e.episode_number, e.title_ar, e.title_en, "
                        "e.description_ar, e.description_en, e.release_date, e.duration from episodes e join titles t on t.id = e.title_id "
                        "where e.available = 1 and t.available = 1 and t.type in ('SERIES', 'PROGRAM')"):
        episodes[str(r[1])].append(dict(zip(EP_FIELDS, list(r[:5]) + [plain(x) for x in r[5:9]] + [r[9], r[10]])))
    people = defaultdict(lambda: defaultdict(list))
    for tid, ar, en, role in db.execute("select title_id, name_ar, name_en, role from people"):
        people[str(tid)][role or ""] += [n for n in (ar, en) if n]
    movies = db.execute("select count(*) from titles where available = 1 and type = 'MOVIE'").fetchone()[0]
    db.close()
    return {"titles": titles, "episodes": episodes, "people": people, "movies": movies}


def _fill(target, loc, value):
    if value and not (target.get(loc) or "").strip():
        target[loc] = value
        return True
    return False


def _episode_title(loc, text, shows):
    return "" if label(text) else wr.title(loc, text or "", shows)


def _description(loc, desc, title):
    """The index often repeats the episode title (or its label) as the description; that is not a synopsis."""
    desc = (desc or "").strip()
    if not desc or label(desc):
        return ""
    if len(desc) < 60 and wr.norm(desc) == wr.norm(title or ""):
        return ""
    return desc


def enrich(works, index):
    """Fill missing Shahid text of Watcher-Data works from the index, in place. Returns counts of filled fields."""
    filled = Counter()
    for w in works:
        t = index["titles"].get(w["id"])
        if not t:
            continue
        filled["shows_joined"] += 1
        for loc in ("ar", "en"):
            filled["show_title_" + loc] += _fill(w["titles"], loc, (t["title_" + loc] or "").strip())
            filled["show_description_" + loc] += _fill(w["descriptions"], loc, (t["description_" + loc] or "").strip())
        shows = [x for x in list(w["titles"].values()) + [t["title_ar"], t["title_en"]] if x]
        eps = {str(e["id"]): e for e in index["episodes"].get(w["id"], [])}
        for s in w["seasons"]:
            for e in s["episodes"]:
                x = eps.get(e["id"])
                if not x:
                    continue
                filled["episodes_joined"] += 1
                for loc in ("ar", "en"):
                    raw = (x["title_" + loc] or "").strip()
                    title = _episode_title(loc, raw, shows)
                    if raw and not title and not (e["titles"].get(loc) or "").strip():
                        filled["episode_title_%s_label_or_noise" % loc] += 1
                    filled["episode_title_" + loc] += _fill(e["titles"], loc, title)
                    filled["episode_description_" + loc] += _fill(e["descriptions"], loc, _description(loc, x["description_" + loc], x["title_" + loc]))
    return filled


def _number(v):
    return int(v) if re.fullmatch(r"\d+", str(v if v is not None else "").strip()) else None


def new_works(index, known_ids):
    """Shahid series and programs that Watcher-Data does not list, as works (same shape as load_works())."""
    out = []
    for tid, t in sorted(index["titles"].items()):
        if tid in known_ids:
            continue
        seasons = defaultdict(list)
        for e in index["episodes"].get(tid, []):
            seasons[(str(e["season_id"]), _number(e["season_number"]))].append(e)
        shows = [x for x in (t["title_ar"], t["title_en"]) if x]
        built, years = [], {_number(t["year"])}
        for (sid, n), eps in seasons.items():
            if not n:
                continue
            rows = []
            for e in sorted(eps, key=lambda e: e["n"] or 0):
                titles = {loc: _episode_title(loc, e["title_" + loc], shows) for loc in ("ar", "en")}
                descs = {loc: _description(loc, e["description_" + loc], e["title_" + loc]) for loc in ("ar", "en")}
                rows.append({"id": str(e["id"]), "n": e["n"], "titles": {k: v for k, v in titles.items() if v},
                             "descriptions": {k: v for k, v in descs.items() if v}, "date": str(e["release_date"] or "")[:10],
                             "secs": e["duration"] if isinstance(e["duration"], (int, float)) else 0})
            built.append({"id": sid, "number": n, "episodes": rows, "year": None, "descriptions": {}})
        years.discard(None)
        people = index["people"].get(tid, {})
        dialect = t["dialect"] or ""
        arabic = None
        if "مدبلج" in dialect:
            arabic = False
        elif dialect.strip() and not re.search("لا ينطبق|متعدد|الإنجليزية|الفرنسية|الأجنبية", dialect):
            arabic = True
        out.append({"platform": "shahid", "id": tid, "titles": {k: v for k, v in (("ar", t["title_ar"]), ("en", t["title_en"])) if v},
                    "descriptions": {k: v for k, v in (("ar", t["description_ar"]), ("en", t["description_en"])) if v},
                    "seasons": sorted(built, key=lambda s: s["number"]), "years": years, "arabic": arabic,
                    "cast": list(people.get("cast", [])) + list(people.get("presenter", [])),
                    "directors": list(people.get("director", [])), "from_index": True})
    return out


def digest(path):
    return hashlib.sha256(open(path, "rb").read()).hexdigest()[:16] if path and os.path.exists(path) else ""
