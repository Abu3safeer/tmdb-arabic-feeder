"""Watcher-Data (raw text of Shahid, StarzPlay, TOD, Prime Video and Netflix): cleaning and strict matching rules.

Everything here is a pure function; the downloads and TMDB calls are in build_watcher_text.py.

  clean_work     raw platform text -> text worth putting on TMDB (no "Episode 3", no "watch ...", no repeats)
  identity       is this TMDB show really the platform's show? (title + year + cast / titles / dates / counts)
  check_seasons  which seasons have exactly TMDB's numbering; everything else is held as an episode mismatch
  map_other_numbering  held seasons whose episodes can each be shown to be one TMDB episode (see there)
  merge_shows    one payload per TMDB show from all platforms

A season is ready when its episode numbers are exactly TMDB's numbers, or when every episode used from it has been
matched to TMDB's own season and episode number. Arabic platforms often cut one long episode into two or three: such
episodes do not exist on TMDB, so they are listed and never written.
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


# ------------------------------------------------------------------ seasons cut or numbered differently
# TMDB keeps one numbering. A platform season that does not follow it is only used episode by episode, and only
# when each platform episode is shown to be one particular TMDB episode:
#   content     its title or synopsis is that of exactly one episode of the show; an episode without either is
#               accepted only between two such episodes with the same number of steps on both sides
#   dates       same number and same air date
#   group       an Episode Group on TMDB (it lists real season/episode numbers) has exactly the platform's seasons
#   same_seasons  nearly all seasons have TMDB's length, this one too; only another season is incomplete
#   whole_show  platform and TMDB have the same total, only the season borders differ
#   runtime     the lengths of the episodes follow TMDB's, and only at this position
# Lengths must fit in every method: a long episode cut into two or three has no TMDB episode of its own.
SPECIAL = re.compile(r"special|extra|bonus|\bova|unaired|pilot|حلقات خاصة", re.I)


def _tokens(t):
    return {w for w in norm(t).split() if len(w) > 2}


def _overlap(a, b):
    return len(a & b) / len(a | b) if min(len(a), len(b)) > 5 else 0.0


def tmdb_line(details):
    """All regular episodes in TMDB's order. details = {season: [{n, name, date, runtime, overview, name_ar, overview_ar}]}."""
    return [{"s": s, "n": e["n"], "name": e["name"], "date": e["date"], "runtime": e.get("runtime") or 0,
             "t": e["name"] if comparable(e["name"]) else "", "ar": title("ar", e.get("name_ar")),
             "o": _tokens(e.get("overview")), "oar": _tokens(e.get("overview_ar"))}
            for s in sorted(details) if s > 0 for e in sorted(details[s], key=lambda x: x["n"])]


def _close(a, b):
    """ratio(a, b) >= 0.9 for two normalised names, without the slow comparison when it cannot be."""
    if not a or not b:
        return False
    if a == b:
        return True
    if 2 * min(len(a), len(b)) < 0.9 * (len(a) + len(b)) or re.findall(r"\d+", a) != re.findall(r"\d+", b):
        return False
    m = SequenceMatcher(None, a, b)
    return m.quick_ratio() >= 0.9 and m.ratio() >= 0.9


def _features(work, eps):
    shows = list(work["titles"].values())
    out = []
    for e in eps:
        t = title("en", e["titles"].get("en"), shows)
        out.append({"id": e["id"], "n": e["n"], "date": e.get("date") or "", "secs": e.get("secs") or 0, "t": t if comparable(t) else "",
                    "ar": title("ar", e["titles"].get("ar"), shows), "o": _tokens(e["descriptions"].get("en")), "oar": _tokens(e["descriptions"].get("ar"))})
    return out


def _length_fits(f, c, usual=0):
    """False when the platform's video is clearly a part of the episode, or two episodes in one."""
    if not f["secs"]:
        return True
    minutes = f["secs"] / 60
    if c["runtime"]:
        return 0.6 <= minutes / c["runtime"] <= 1.6
    return not usual or 0.6 <= minutes / usual <= 1.6


def _same_length(rows, line):
    """(known lengths, do they fit as a whole). rows = [(features, position)]."""
    q = sorted(f["secs"] / 60 / line[i]["runtime"] for f, i in rows if f["secs"] and line[i]["runtime"])
    mid = q[len(q) // 2] if q else 0
    return len(q), 0.75 <= mid <= 1.3 and sum(abs(x - mid) <= 0.1 * mid for x in q) >= 0.85 * len(q)


def _contradicts(f, c):
    return bool(f["t"] and c["t"]) and ratio(f["t"], c["t"]) < 0.45


def _by_content(feats, line):
    """{index in feats: position in line} from titles and synopses, or {} when the season as a whole is not convincing."""
    N = [(norm(c["t"]), norm(c["ar"])) for c in line]
    found = {}
    for k, f in enumerate(feats):
        t, ar, best = norm(f["t"]), norm(f["ar"]), []
        for i, c in enumerate(line):
            v = _close(t, N[i][0]) + _close(ar, N[i][1]) + (_overlap(f["o"], c["o"]) >= 0.5) + (_overlap(f["oar"], c["oar"]) >= 0.5)
            if v:
                best.append((v, i))
        best.sort(reverse=True)
        if best and (len(best) == 1 or best[1][0] < best[0][0]):
            found[k] = (best[0][1], best[0][0])
    usual = sorted(f["secs"] / 60 for f in feats if f["secs"])
    usual = usual[len(usual) // 2] if usual else 0
    told = [k for k, f in enumerate(feats) if f["t"] or f["o"] or f["oar"]]
    if len(found) < 3 or len(found) < 0.6 * len(told):
        return {}
    twice = Counter(i for i, _ in found.values())
    sure = {k: i for k, (i, v) in found.items() if twice[i] == 1 and not (_contradicts(feats[k], line[i]) and v < 2)}
    # one alone, far from where its neighbours are, is a coincidence of names
    keep = {}
    for k, i in sure.items():
        near = [sure[j] for j in range(k - 3, k + 4) if j != k and j in sure]
        if found[k][1] >= 2 or any(abs(i - x) <= 6 for x in near):
            keep[k] = i
    out = {k: i for k, i in keep.items() if _length_fits(feats[k], line[i], usual)}
    # episodes without a text of their own
    first = {i for i, c in enumerate(line) if i == 0 or line[i - 1]["s"] != c["s"]}
    last = {i for i, c in enumerate(line) if i + 1 == len(line) or line[i + 1]["s"] != c["s"]}
    at, taken = sorted(keep), set(twice)

    def fill(ks, shift):
        if all(k not in found and k + shift not in taken and not _contradicts(feats[k], line[k + shift]) and
               _length_fits(feats[k], line[k + shift], usual) for k in ks):
            out.update({k: k + shift for k in ks})

    steps = all(b["n"] == a["n"] + 1 for a, b in zip(feats, feats[1:]))
    if steps and at:
        for a, b in zip(at, at[1:]):
            if 1 < b - a <= 8 and keep[b] - keep[a] == b - a:
                fill(range(a + 1, b), keep[a] - a)
        if 0 < at[0] <= 3 and keep[at[0]] - at[0] in first and at[1:2] == [at[0] + 1]:
            fill(range(at[0]), keep[at[0]] - at[0])
        if 0 < len(feats) - 1 - at[-1] <= 3 and keep[at[-1]] + len(feats) - 1 - at[-1] in last and at[-2:-1] == [at[-1] - 1]:
            fill(range(at[-1] + 1, len(feats)), keep[at[-1]] - at[-1])
    return out


def _by_date(feats, where, number):
    """Same season and number and the same air date."""
    rows = [(k, where.get((number, f["n"]))) for k, f in enumerate(feats)]
    rows = [(k, c) for k, c in rows if c is not None and feats[k]["date"] and c[1]["date"]]
    same = {k: c[0] for k, c in rows if feats[k]["date"] == c[1]["date"] and not _contradicts(feats[k], c[1]) and _length_fits(feats[k], c[1])}
    if len(same) < 4 or len(same) < 0.8 * len(rows) or len(rows) < 0.8 * len(feats) or len({feats[k]["date"] for k in same}) < 0.8 * len(same):
        return {}
    return same


def _by_runtime(feats, line, own):
    """[positions] when the lengths follow TMDB's in one place of the show only, else None. own = the place with the same numbers."""
    size = len(feats)
    if size < 6 or any(not f["secs"] for f in feats):
        return None
    off = []
    for a in range(len(line) - size + 1):
        known = sorted(f["secs"] / 60 - line[a + k]["runtime"] for k, f in enumerate(feats) if line[a + k]["runtime"])
        if len(known) < 0.8 * size:
            continue
        mid = known[len(known) // 2]
        off.append((sum(min(abs(x - mid), 10) for x in known) / len(known) + (0 if abs(mid) <= 4 else 99), a, len(known) == size))
    off.sort()
    if len(off) < 2 or not off[0][2] or off[1][0] < max(2.0, 2.5 * off[0][0]):
        return None
    if off[0][0] <= 1.0 if off[0][1] == own else (off[0][0] <= 0.6 and size >= 8):
        return list(range(off[0][1], off[0][1] + size))
    return None


def _skips(s):
    """True when the platform's own names ("Episode 6" as number 5) show that something is left out or added."""
    d = [int(m.group(1)) - e["n"] for e in s["episodes"] if e["n"] for m in [re.fullmatch(r"(?:episode|ep)\s*(\d+)", norm(e["titles"].get("en")))] if m]
    return len(set(d)) > 1


def _lists(work):
    """{season: numbers} of the seasons that are numbered 1..n without a gap."""
    out, times = {}, Counter(s["number"] for s in work["seasons"])
    for s in work["seasons"]:
        have = [e["n"] for e in s["episodes"]]
        if times[s["number"]] == 1 and None not in have and sorted(have) == list(range(1, len(have) + 1)):
            out[s["number"]] = len(have)
    return out


def _group_places(work, groups, where):
    """{season: [positions]} from the Episode Groups that are cut like the platform; groups that disagree cancel out."""
    mine, found = _lists(work), defaultdict(list)
    total = len(where)
    for g in groups:
        parts = [p for p in g["groups"] if p["episodes"] and not SPECIAL.search(p["name"]) and any(s for s, _ in p["episodes"])]
        flat = [x for p in parts for x in map(tuple, p["episodes"]) if x[0]]
        if len(set(flat)) != len(flat) or len(flat) < 0.9 * total:
            continue
        fits = {}
        for s, count in mine.items():
            if s <= len(parts) and len(parts[s - 1]["episodes"]) == count:
                m = re.search(r"(?:season|part|saison|الموسم|الجزء)\s*(\d+)", parts[s - 1]["name"], re.I)
                if not m or int(m.group(1)) == s:
                    fits[s] = [where[x][0] if x in where else None for x in map(tuple, parts[s - 1]["episodes"])]
        whole = len(mine) == len(work["seasons"]) and len(fits) == len(mine)
        for s, places in fits.items():
            before = all(x in fits for x in mine if x < s) and (whole or len(fits) >= 3 or len(mine) == 1)
            if before and (len(fits) >= 2 or mine[s] >= 20):
                found[s].append((places, g["id"]))
    return {s: rows[0] for s, rows in found.items() if all(r[0] == rows[0][0] for r in rows)}


def map_other_numbering(work, details, groups, held):
    """{platform season: {"by": method, "rows": [(item id, tmdb season, tmdb number)]}} for held seasons that can be proven."""
    line = tmdb_line(details)
    where = {(c["s"], c["n"]): (i, c) for i, c in enumerate(line)}
    if not line or len(where) != len(line):
        return {}
    mine, by_group, out = _lists(work), _group_places(work, groups, where), {}
    # the whole show, only cut elsewhere
    numbers = sorted(mine)
    whole = (len(mine) == len(work["seasons"]) and numbers == list(range(1, len(numbers) + 1)) and sum(mine.values()) == len(line) >= 20
             and all([c["n"] for c in line if c["s"] == s] == list(range(1, 1 + sum(c["s"] == s for c in line))) for s in {c["s"] for c in line}))
    start = {s: sum(mine[x] for x in numbers if x < s) for s in numbers}
    size = Counter(c["s"] for c in line)
    equal = {s for s in numbers if size[s] == mine[s] and all((s, n) in where for n in range(1, mine[s] + 1))}
    parallel = equal if len(equal) >= 4 and len(equal) >= 0.75 * len(work["seasons"]) else set()
    for h in held:
        for s in (s for s in work["seasons"] if s["number"] == h["season"]):
            feats = sorted(_features(work, s["episodes"]), key=lambda f: f["n"] or 0)
            places, by = _by_content(feats, line), "content"
            group = by_group.get(h["season"])
            if places and group:
                # titles and group say the same: the group also places the episodes without a text of their own
                same = sum(group[0][k] == i for k, i in places.items())
                if same >= 0.9 * len(places):
                    taken = set(places.values())
                    places.update({k: i for k, i in enumerate(group[0]) if k not in places and i is not None and i not in taken
                                   and feats[k]["secs"] and line[i]["runtime"] and not _contradicts(feats[k], line[i]) and _length_fits(feats[k], line[i])})
                else:
                    group = None
            if not places:
                places, by = _by_date(feats, where, s["number"]), "dates"
            if not places and h["season"] in mine and h["reason"] != "titles_disagree":
                tries = []
                if group:
                    tries.append(("group", group[0]))
                if whole:
                    tries.append(("whole_show", list(range(start[h["season"]], start[h["season"]] + len(feats)))))
                if h["season"] in parallel and h["reason"] in ("earlier_season_differs", "season_not_confirmed"):
                    tries.append(("same_seasons", [where[h["season"], f["n"]][0] for f in feats]))
                spots = _by_runtime(feats, line, where.get((s["number"], 1), (None,))[0])
                tries = ([] if _skips(s) else tries) + ([("runtime", spots)] if spots else [])
                for by, spots in tries:
                    rows = [(f, i) for f, i in zip(feats, spots) if i is not None]
                    known, fit = _same_length(rows, line)
                    told = [(f, i) for f, i in rows if f["t"] and line[i]["t"]]
                    against = sum(_contradicts(f, line[i]) for f, i in told)
                    year = int((line[rows[0][1]]["date"] or "0")[:4] or 0) if rows else 0
                    if not rows or not fit or known < 0.5 * len(rows) or (len(told) >= 3 and against > 0.25 * len(told)) or (s.get("year") and year > s["year"] + 1):
                        continue
                    places = {k: i for k, (f, i) in enumerate(zip(feats, spots)) if i is not None and not _contradicts(f, line[i]) and _length_fits(f, line[i])}
                    break
            if places:
                got = out.setdefault(h["season"], {"by": by, "rows": []})
                if group and by in ("content", "group"):
                    got["group"] = group[1]
                got["rows"] += [(feats[k]["id"], line[i]["s"], line[i]["n"]) for k, i in sorted(places.items())]
    # two seasons of one work never fill the same episode
    many = Counter(r[1:] for m in out.values() for r in m["rows"])
    for m in out.values():
        m["rows"] = [r for r in m["rows"] if many[r[1:]] == 1]
    return {s: m for s, m in out.items() if m["rows"]}

# ------------------------------------------------------------------ one payload per TMDB show
def merge_shows(parts):
    """parts = [{platform, work, tv, name, ready, texts, mapped?, targets?, sizes?}] -> {tv: payload}. Each field from the
    first platform that has it. Episodes of seasons with TMDB's numbering are checked by season (counts), mapped ones
    each by its own date and name (mapped)."""
    by_tv = defaultdict(list)
    for p in parts:
        by_tv[p["tv"]].append(p)
    out = {}
    for tv, rows in by_tv.items():
        rows.sort(key=lambda p: (PLATFORMS.index(p["platform"]), p["work"]))
        raw, seasons, used, mapped, sizes, strict = defaultdict(dict), {}, set(), {}, {}, set()
        for p in rows:
            ids = {str(i): "%s:%s" % (s, n) for s, eps in p["ready"].items() for i, n in eps}
            strict |= set(ids.values())
            for m in (p.get("mapped") or {}).values():
                for i, s, n in m["rows"]:
                    key = ids[str(i)] = "%s:%s" % (s, n)
                    mapped[key] = p["targets"][key]
                    sizes[str(s)] = p["sizes"][str(s)]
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
                       "counts": {str(s): c for s, c in sorted(seasons.items()) if any(k in strict and k.startswith("%s:" % s) for k in keys)},
                       "pairs": [[k] + list(map(int, k.split(":"))) for k in keys], "texts": raw}
            mapped = {k: mapped[k] for k in keys if k in mapped}
            if mapped:
                out[tv].update(mapped=mapped, strict=[k for k in keys if k in strict and k in mapped],
                               sizes={s: c for s, c in sorted(sizes.items()) if any(k.startswith(s + ":") for k in mapped)})
    return out


def _same_episode(was, now, unchanged, live):
    """Is this still the episode that was verified? was = [date, name] of then, now = {n, name, date}, live = its season now."""
    if not now:
        return False
    date, name = was
    if comparable(name) and comparable(now["name"]):
        return ratio(name, now["name"]) >= 0.8 or (unchanged and bool(date) and date == now["date"])
    if unchanged:
        return not date or date == now["date"]
    return bool(date) and date == now["date"] and sum(e["date"] == date for e in live) == 1


def still_same(payload, seasons):
    """(pairs that are still what was verified, [seasons with episodes left out]). seasons = {number: [{n, name, date}]}.
    A season with TMDB's numbering must have the same numbers. A mapped episode must exist and be the same episode;
    its season may have grown, and it never has to be as long as the platform's."""
    numbers = {s: sorted(e["n"] for e in eps) for s, eps in seasons.items()}
    ok = {int(s) for s, c in payload["counts"].items() if numbers.get(int(s)) == list(range(1, c + 1))}
    mapped, both = payload.get("mapped") or {}, set(payload.get("strict") or ())
    pairs, moved = [], {int(s) for s in payload["counts"] if int(s) not in ok}
    for key, s, n in payload["pairs"]:
        fine = s in ok or (key in mapped and key not in both)
        if fine and key in mapped:
            live = seasons.get(s) or []
            fine = _same_episode(mapped[key], next((e for e in live if e["n"] == n), None), len(live) == payload["sizes"][str(s)], live)
        if fine:
            pairs.append((key, s, n))
        else:
            moved.add(s)
    return pairs, sorted(moved)
