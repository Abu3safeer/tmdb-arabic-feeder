"""Watcher-Data (raw text of Shahid, StarzPlay, TOD, Prime Video and Netflix): cleaning and strict matching rules.

Everything here is a pure function; the downloads and TMDB calls are in build_watcher_text.py.

  clean_work     raw platform text -> text worth putting on TMDB (no "Episode 3", no "watch ...", no repeats)
  identity       is this TMDB show really the platform's show? (title + year + cast / titles / dates / counts)
  check_seasons  which seasons have exactly TMDB's numbering; everything else is held as an episode mismatch
  merge_shows    one payload per TMDB show from all platforms

A season is only ready when its episode numbers are exactly TMDB's numbers. Arabic platforms often cut one long
episode into two or three, or put all seasons into one: such seasons are listed and never written.
Text is never translated: a field holds what the platform published in that language, or nothing.
"""
import re
import unicodedata
from collections import Counter, defaultdict
from difflib import SequenceMatcher

from . import langs

PLATFORMS = ("shahid", "netflix", "starzplay", "amazon", "tod")  # the first one with a text provides it
LOCALES = {"ar": "ar-SA", "en": "en-US", "fr": "fr-FR", "hi": "hi-IN", "ta": "ta-IN", "te": "te-IN", "id": "id-ID"}
SCRIPT = {"ar": "\u0600-\u06ff\u0750-\u077f", "hi": "\u0900-\u097f", "ta": "\u0b80-\u0bff", "te": "\u0c00-\u0c7f"}
SHOW = "show"

# ------------------------------------------------------------------ text
_NUM = r"[\d\u0660-\u0669]+"
_EP = r"(?:ال)?(?:حلقة|حلقه)|episode|epis[oó]dio|épisode|ep\.?|e"
# "Show S2 | E3 Title", "Show | EP 1", "Show | الحلقة 7", "Show S1 | E1"
PIPE = re.compile(r"^.*?\|\s*(?:%s)\s*[#.]?\s*%s(?!\w)\s*[:\-–—|.]*\s*(?P<rest>.*)$" % (_EP, _NUM), re.I | re.S)
# "Show: Season 4 Episode 4 Title"
LONG = re.compile(r"^(?:.*?[:\-–—|]\s*)?season\s*%s\s*[,:\-–—|]?\s*episode\s*%s(?!\w)\s*[:\-–—|.]*\s*(?P<rest>.*)$" % (_NUM, _NUM), re.I | re.S)
# "Episode 5: Title", "الحلقة 9  عنوان" (a separator or a double space must follow the number)
LEAD = re.compile(r"^(?:%s)\s*[#.]?\s*%s(?:\s*[:\-–—|]+\s*|\s{2,})(?P<rest>\S.*)$" % (_EP, _NUM), re.I | re.S)
CODE = re.compile(r"^(?:s\s*%s\s*[\s|:,.\-–]*)?(?:%s)\s*[#.]?\s*%s$|^s\s*%s$" % (_NUM, _EP, _NUM, _NUM), re.I)
_ORD = ("الأولى|الاولى|الأول|الثانية|الثالثة|الرابعة|الخامسة|السادسة|السابعة|الثامنة|التاسعة|العاشرة|الأخيرة|الاخيرة|"
        "الحادية عشرة?|الثانية عشرة?|الثالثة عشرة?|الرابعة عشرة?|الخامسة عشرة?|السادسة عشرة?|السابعة عشرة?|"
        "الثامنة عشرة?|التاسعة عشرة?|العشرون|العشرين|الثلاثون|الثلاثين|"
        "(?:الحادية|الواحدة|الثانية|الثالثة|الرابعة|الخامسة|السادسة|السابعة|الثامنة|التاسعة) و\\s?(?:العشرون|العشرين|الثلاثون|الثلاثين)")
ORDINAL = re.compile(r"^(?:ال)?(?:حلقة|حلقه)\s+(?:%s)$" % _ORD)
ORDINAL_EN = re.compile(r"^(?:(?:the\s+)?(?:last|final|first)\s+episode|episode\s+(?:one|two|three|four|five|six|seven|eight|nine|ten))$", re.I)
SEASON_NAME = re.compile(r"^(?:season|series|saison|ال?موسم)\s*(?:%s|ال\S+)$" % _NUM, re.I)
CLIP = re.compile(r"^(?:trailer|teaser|promo|recap|sneak peek|coming soon|إعلان|الإعلان|برومو|البرومو|ملخص|قريبا|قريباً)\b[\s\d:|\-]*$", re.I)
# English words spelled in Arabic letters ("ذا سترو كوليكشن آند ذا ..."): not a title in Arabic
SPELLED = re.compile(r"(?:^|\s)(?:ذا|آند|أوف|اوف|ذي|وذ|ويذ)(?=\s|$)")
TAG = re.compile(r"^\s*(?:الحلقة الأخيرة|الحلقة الاخيرة|الحلقة الأولى|حصريا?ً?|season finale|series finale|season premiere|"
                 r"series premiere|exclusive|new episode)\s*[:\-–—!]\s*", re.I)
PROMO = re.compile(r"^\s*[\"«“]?(?:شاهد|شاهدوا|شاهدي|تابع|تابعوا|تابعونا|لا تفوت|لا تفوتوا|استمتعوا? بمشاهدة|"
                   r"watch|catch up|catch all|don['’]?t miss|stream|tune in|enjoy watching)(?=[\s:\"«“,،!])", re.I)
PROMO_ANY = re.compile(r"(?:على|عبر)\s+(?:منصة\s+)?(?:شاهد(?:\s+VIP)?|TOD|تود|ستارز\s?بلاي|STARZPLAY|beIN CONNECT)(?=\s|[.!،]|$)|"
                       r"\b(?:only|now|exclusively|streaming|available)\s+on\s+(?:shahid|tod|starzplay|bein connect|prime video|netflix)\b", re.I)


def share(chars, text):
    letters = [c for c in text if unicodedata.category(c)[0] in "LM"]
    return sum(1 for c in letters if re.match("[%s]" % chars, c)) / len(letters) if letters else 0.0


def right_script(loc, text):
    """The text is written in this language's letters (a missing translation is often answered in English)."""
    if loc in SCRIPT:
        if share(SCRIPT[loc], text) < 0.6:
            return False
        return loc != "ar" or not re.search("[\u0679\u067e\u0686\u0688\u0691\u0698\u06a9\u06af\u06cc\u06d2]{1}.*[\u0679\u067e\u0686\u0688\u0691\u0698\u06a9\u06cc\u06d2]", text)
    return share("A-Za-z\u00c0-\u024f", text) >= 0.6


def norm(t):
    """For comparing names: no case, accents, punctuation or Arabic spelling variants."""
    t = unicodedata.normalize("NFKD", t or "").lower()
    t = "".join(c for c in t if not unicodedata.combining(c)).replace("&", " and ")
    t = t.translate(str.maketrans("أإآٱىةؤئ", "اااايهوي", "ـ'’‘\u0060"))
    t = re.sub(r"[\W_]+", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def title(loc, text, shows=()):
    """The episode's own title without show name and numbering; '' when there is nothing else in it."""
    t = langs.clean(str(text or "").replace("\t", "  "), False) if "  " not in str(text or "") else str(text).strip()
    for rx in (PIPE, LONG, LEAD):
        m = rx.match(t)
        if m:
            t = m.group("rest")
            break
    t = langs.usable_title(t).strip(" |-–—:")
    n = norm(t)
    if not n or CODE.match(t) or ORDINAL.match(t) or ORDINAL_EN.match(t) or SEASON_NAME.match(t) or CLIP.match(t) or not right_script(loc, t):
        return ""
    if loc == "ar" and SPELLED.search(t):
        return ""
    for s in shows:
        s = norm(s)
        if s and n.startswith(s) and re.fullmatch(r"(?:\s*(?:season|series|s|episode|ep|e|part|الموسم|الحلقه|حلقه|موسم)?\s*\d*)*", n[len(s):]):
            return ""  # only the show's name, with or without a number
    return t


def overview(loc, text, ttl="", same=()):
    t = TAG.sub("", langs.clean(text, True))
    o = langs.usable_overview(t, ttl)
    if not o or PROMO.match(o) or PROMO_ANY.search(o) or not right_script(loc, o):
        return ""
    return "" if norm(o) in same else o


def _repeat_key(text):
    return re.sub(r"\d+", "#", norm(text))


def clean_work(work):
    """{locale: {item id: (title, overview)}} of one work: only text that says something about that item."""
    shows = [t for t in work["titles"].values() if t]
    raw = {}
    show_ovs = {norm(o) for o in work["descriptions"].values()} | {
        norm(o) for s in work["seasons"] for o in (s.get("descriptions") or {}).values()} | {norm(t) for t in shows}
    eps = [e for s in work["seasons"] for e in s["episodes"]]
    for loc, code in LOCALES.items():
        ts = {e["id"]: title(loc, e["titles"].get(loc), shows) for e in eps}
        os_ = {e["id"]: overview(loc, e["descriptions"].get(loc), e["titles"].get(loc) or "", show_ovs) for e in eps}
        many_t = Counter(norm(t) for t in ts.values() if t)
        many_o = Counter(_repeat_key(o) for o in os_.values() if o)
        items = {}
        for i in ts:
            t, o = ts[i], os_[i]
            if t and many_t[norm(t)] > 2:
                t = ""  # one label for many episodes ("Highlights")
            if o and many_o[_repeat_key(o)] > 1:
                o = ""  # the same synopsis on several episodes describes none of them
            if t or o:
                items[i] = (t, o)
        t = langs.usable_title(work["titles"].get(loc) or "")
        if not right_script(loc, t) or re.search(r"\||\bS\d+\b|\bseason\b|الموسم|موسم \d|مدبلج|مترجم|\bdub|\b4k\b", t, re.I) or (loc == "ar" and SPELLED.search(t)):
            t = ""
        o = overview(loc, work["descriptions"].get(loc), work["titles"].get(loc) or "")
        if t or o:
            items[SHOW] = (t, o)
        if items:
            raw[code] = items

    def detector(code, text):
        return right_script("ar", text) if code == "ar-SA" else langs.looks_like(code, text)

    return langs.genuine_texts(raw, detector)[0]


# ------------------------------------------------------------------ is it the same show?
def ratio(a, b):
    a, b = norm(a), norm(b)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    if re.findall(r"\d+", a) != re.findall(r"\d+", b):
        return 0.3
    return SequenceMatcher(None, a, b).ratio()


def comparable(t):
    return bool(t) and not langs.is_generic(t) and not CODE.match(t) and not ORDINAL_EN.match(t) and len(norm(t)) >= 3


def _people(names):
    return {re.sub(r"\b(al|el|bin|ibn|abu)\b|\s", "", norm(n)) for n in names if n and len(norm(n)) > 4}


def people_hits(a, b):
    """How many names of a are in b (Arabic names have many Latin spellings, so close ones count)."""
    a, b = _people(a), _people(b)
    return sum(1 for x in a if x in b or any(x[:1] == y[:1] and SequenceMatcher(None, x, y).ratio() >= 0.86 for y in b))


def episode_evidence(work, tm, season=None):
    """English titles and dates of equally numbered episodes: (compared, agree, disagree, dates compared, dates equal)."""
    comp = agree = dis = dated = same = 0
    for s in work["seasons"]:
        if season is not None and s["number"] != season:
            continue
        there = {e["n"]: e for e in tm["seasons"].get(s["number"]) or []}
        for e in s["episodes"]:
            o = there.get(e["n"])
            if not o:
                continue
            t = title("en", e["titles"].get("en"), work["titles"].values())
            if comparable(t) and comparable(o["name"]):
                comp += 1
                r = ratio(t, o["name"])
                agree += r >= 0.8
                dis += r < 0.45
            if e.get("date") and o.get("date"):
                dated += 1
                same += abs(_days(e["date"]) - _days(o["date"])) <= 2
    return comp, agree, dis, dated, same


def _days(d):
    from datetime import date
    try:
        return date.fromisoformat(d[:10]).toordinal()
    except ValueError:
        return -10 ** 6


def identity(work, tm):
    """(accepted, score, why). tm = the TMDB show, see build_watcher_text.structure()."""
    names = [t for k, t in work["titles"].items() if k in ("en", "ar", "fr", "und") and t]
    best = max((ratio(a, b) for a in names for b in tm["names"]), default=0)
    exact = best == 1.0
    first = int((tm.get("first") or "0")[:4] or 0)
    years = sorted(y for y in work["years"] if y)
    if not first or (years and first > years[-1] + 1):
        return False, 0, "TMDB show is newer than the platform's"
    near_year = bool(years) and min(abs(first - y) for y in years) <= 1
    cast = people_hits(work["cast"], tm["cast"])
    can_cast = min(len(_people(work["cast"])), len(_people(tm["cast"])))
    crew = people_hits(work["directors"], tm["crew"])
    comp, agree, dis, dated, same = episode_evidence(work, tm)
    ov = max((SequenceMatcher(None, norm(work["descriptions"].get(k)), norm(tm["overview"].get(k))).ratio()
              for k in ("en", "ar") if len(work["descriptions"].get(k) or "") > 40 and len(tm["overview"].get(k) or "") > 40), default=0)
    titles_ok = agree >= 3 and agree / comp >= 0.6 and dis / comp <= 0.25
    dates_ok = same >= 3 and same / dated >= 0.6
    counts = [(len(s["episodes"]), len(tm["seasons"].get(s["number"]) or [])) for s in work["seasons"]]
    # every season TMDB lists has the platform's length, starting with the first (a new season may not be on TMDB yet)
    listed = [(a, b) for a, b in counts if b]
    equal = bool(listed) and counts[0][1] > 0 and work["seasons"][0]["number"] == 1 and all(a == b for a, b in listed) and sum(a for a, _ in listed) >= 5
    people = cast >= 2 or (cast >= 1 and can_cast <= 2) or (crew >= 1 and near_year)
    score = (3 if exact else 0) + min(cast, 4) + 2 * min(crew, 1) + 3 * titles_ok + 3 * dates_ok + 2 * (ov >= 0.6) + equal + near_year
    note = "name %.2f, cast %d/%d, crew %d, titles %d/%d, dates %d/%d, overview %.2f, counts %s" % (
        best, cast, can_cast, crew, agree, comp, same, dated, ov, "equal" if equal else "differ")
    if comp >= 5 and dis / comp > 0.5 and not (cast >= 2 or crew):
        return False, score, "other episode titles: " + note
    if can_cast >= 4 and cast == 0 and not (titles_ok or dates_ok):
        return False, score, "other cast: " + note
    if work["arabic"] is not None and work["arabic"] != (tm["language"] == "ar") and not (cast >= 2 or crew or titles_ok):
        return False, score, "other original language: " + note
    if exact and (people or titles_ok or dates_ok or ov >= 0.6):
        return True, score, note
    if exact and near_year and equal:
        return True, score, note
    if best >= 0.85 and (cast >= 2 or titles_ok or dates_ok or (ov >= 0.75 and near_year)):
        return True, score, note
    if (cast >= 4 and near_year) or (titles_ok and agree >= 6) or (cast >= 2 and near_year and (titles_ok or dates_ok or ov >= 0.6)):
        return True, score, note
    return False, score, "not confirmed: " + note


# ------------------------------------------------------------------ same numbering?
def check_seasons(work, tm):
    """({season: [(item id, n)]} that follow TMDB's numbering exactly, [held seasons with the reason])."""
    ready, held = {}, []
    times = Counter(s["number"] for s in work["seasons"])
    broken = False
    for s in sorted(work["seasons"], key=lambda x: x["number"]):
        n, eps = s["number"], s["episodes"]
        there = tm["seasons"].get(n) or []
        have, want = [e["n"] for e in eps], [e["n"] for e in there]
        comp, agree, dis, dated, same = episode_evidence(work, tm, n)
        by_title = comp >= 3 and agree / comp >= 0.7 and dis / comp <= 0.2
        by_date = dated >= 3 and same / dated >= 0.7
        why = None
        if times[n] > 1:
            why = "duplicate_season"
        elif not there:
            why = "season_not_on_tmdb"
        elif len(set(have)) != len(have):
            why = "duplicate_numbers"
        elif set(have) != set(want) or len(want) != len(set(want)):
            full = set(range(1, len(want) + 1)) == set(want)
            if len(have) == len(want):
                why = "numbers_differ"
            elif full and set(have) < set(want):
                why = "fewer_on_platform"  # still airing, or an incomplete list, or a different cut
            else:
                why = "episode_count"
        elif sorted(want) != list(range(1, len(want) + 1)):
            why = "tmdb_numbering_not_1_to_n"
        elif comp >= 3 and dis / comp > 0.25:
            why = "titles_disagree"
        elif n > 1 and not (by_title or by_date):
            earlier = {x["number"] for x in work["seasons"] if x["number"] < n}
            year = s.get("year")
            air = int((there[0].get("date") or "0")[:4] or 0)
            if broken:
                why = "earlier_season_differs"
            elif len(earlier) != n - 1 and not (year and air and abs(year - air) <= 1):
                why = "season_not_confirmed"
        if why:
            broken = True
            held.append({"season": n, "reason": why, "platform_episodes": len(have), "tmdb_episodes": len(want),
                         "titles_compared": comp, "titles_agree": agree})
            continue
        names = {e["n"]: e["name"] for e in there}
        rows = []
        for e in eps:
            t = title("en", e["titles"].get("en"), work["titles"].values())
            if comparable(t) and comparable(names[e["n"]]) and ratio(t, names[e["n"]]) < 0.45:
                # this one is named differently: is that title another episode's?
                if any(k != e["n"] and comparable(v) and ratio(t, v) >= 0.8 for k, v in names.items()) or not by_title:
                    continue
            rows.append((e["id"], e["n"]))
        ready[n] = rows
    return ready, held


# ------------------------------------------------------------------ one payload per TMDB show
def merge_shows(parts):
    """parts = [{platform, work, tv, name, ready, texts}] -> {tv: payload}. Each field from the first platform that has it."""
    by_tv = defaultdict(list)
    for p in parts:
        by_tv[p["tv"]].append(p)
    out = {}
    for tv, rows in by_tv.items():
        rows.sort(key=lambda p: (PLATFORMS.index(p["platform"]), p["work"]))
        raw, seasons, used = defaultdict(dict), {}, set()
        for p in rows:
            ids = {str(i): "%s:%s" % (s, n) for s, eps in p["ready"].items() for i, n in eps}
            for loc, items in p["texts"].items():
                for i, (t, o) in items.items():
                    key = SHOW if i == SHOW else ids.get(str(i))
                    if not key:
                        continue
                    a, b = raw[loc].get(key, ("", ""))
                    raw[loc][key] = (a or t, b or o)
                    if (t and not a) or (o and not b):
                        used.add(p["platform"])
            for s, eps in p["ready"].items():
                seasons[int(s)] = max(seasons.get(int(s), 0), p["counts"][s])
        raw = {loc: items for loc, items in raw.items() if items}
        keys = sorted({k for items in raw.values() for k in items if k != SHOW}, key=lambda k: tuple(map(int, k.split(":"))))
        if raw:
            out[tv] = {"tv": tv, "name": rows[0]["name"], "platforms": sorted(used), "works": ["%s:%s" % (p["platform"], p["work"]) for p in rows],
                       "counts": {str(s): c for s, c in sorted(seasons.items()) if any(k.startswith("%s:" % s) for k in keys)},
                       "pairs": [[k] + list(map(int, k.split(":"))) for k in keys], "texts": raw}
    return out


def still_same(payload, seasons):
    """Pairs of the seasons TMDB still numbers as when they were verified. seasons = {number: [episode numbers]}."""
    ok = {int(s) for s, c in payload["counts"].items() if sorted(seasons.get(int(s)) or []) == list(range(1, c + 1))}
    return [tuple(p) for p in payload["pairs"] if p[1] in ok], sorted(int(s) for s in payload["counts"] if int(s) not in ok)
