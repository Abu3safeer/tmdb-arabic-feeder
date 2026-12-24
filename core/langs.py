"""Languages: source locale -> TMDB language, and "is this really text in that language?".

Neither Crunchyroll nor Netflix says "not translated". They silently answer with another language
(English, the visitor's country default, or a sibling language). genuine_texts() keeps only text the
source really has in the requested language; everything else is left alone. Nothing is ever translated.
"""
import re
import unicodedata

DEFAULT = "xx-XX"  # not a real locale: shows what the source answers when it has nothing
EN = "en-US"

# Candidate locales. They are only candidates: what a show really has is decided per show, from its text.
# Order matters for text returned under two locales: the first one owns it.
CRUNCHYROLL_LOCALES = [
    "en-US", "ar-SA", "de-DE", "es-419", "es-ES", "fr-FR", "it-IT", "pt-BR", "pt-PT", "ru-RU", "pl-PL",
    "ja-JP", "ko-KR", "zh-TW", "zh-CN", "zh-HK", "th-TH", "vi-VN", "id-ID", "ms-MY", "hi-IN", "ta-IN",
    "te-IN", "tr-TR", "ca-ES"]
NETFLIX_LOCALES = [
    "en-US", "ar-SA", "de-DE", "es-ES", "es-MX", "fr-FR", "fr-CA", "it-IT", "pt-BR", "pt-PT", "ja-JP",
    "ko-KR", "zh-TW", "zh-CN", "zh-HK", "ru-RU", "uk-UA", "pl-PL", "tr-TR", "nl-NL", "sv-SE", "da-DK",
    "nb-NO", "fi-FI", "cs-CZ", "hu-HU", "ro-RO", "hr-HR", "el-GR", "he-IL", "th-TH", "vi-VN", "id-ID",
    "ms-MY", "fil-PH", "hi-IN", "ta-IN", "te-IN", "bg-BG", "sk-SK", "ca-ES", "eu-ES", "gl-ES", "sr-RS"]
TMDB_CODE = {"es-419": "es-MX", "fil-PH": "tl-PH", "nb-NO": "no-NO"}  # all other codes are the same
# TMDB knows two codes for Norwegian: text under either one counts as already present.
ALIASES = {"no-NO": ("nb-NO",), "nb-NO": ("no-NO",)}

# What the language detector may answer for a base language (close relatives are not told apart reliably).
ACCEPT = {
    "id": {"id", "ms", "jv"}, "ms": {"ms", "id"}, "nb": {"no", "nb", "nn", "da"}, "no": {"no", "nb", "nn", "da"},
    "da": {"da", "no", "nb", "nn"}, "hr": {"hr", "bs", "sr", "sl"}, "sr": {"sr", "hr", "bs", "mk"},
    "fil": {"tl"}, "tl": {"tl"}, "gl": {"gl", "pt"}, "hi": {"hi", "mr", "ne"}, "sk": {"sk", "cs"}, "cs": {"cs", "sk"}}

INVISIBLE = re.compile("[\u200b\u200e\u200f\u202a-\u202e\u2060\u2066-\u2069\ufeff]")
URL = re.compile(r"https?://|www\.\S", re.I)
LEAD_TAG = re.compile(r"^\s*\[[^\]\n]{2,60}\]\s*")  # "[Polski lektor dostepny] ..." (dub notice)
# "!نص" typed for a player that draws right-to-left text left-to-right: the mark belongs at the end.
MOVED_MARK = re.compile(r"^([!?\u061f.])(?=[\u0590-\u06ff])([^\n]*[\w\u0590-\u05c7\u064b-\u0652\"'\u00bb)])$")
EPISODE_WORDS = {
    "episode", "episodes", "ep", "e", "chapter", "part", "folge", "teil", "kapitel", "episodio", "capitulo",
    "capítulo", "episódio", "épisode", "chapitre", "partie", "odcinek", "część", "aflevering", "afsnit", "avsnitt",
    "del", "jakso", "osa", "díl", "epizoda", "epizód", "rész", "episodul", "επεισόδιο", "פרק", "эпизод", "серия",
    "епізод", "серія", "эпизоды", "bölüm", "tập", "ตอน", "ตอนที่", "episod", "एपिसोड", "भाग", "அத்தியாயம்", "எபிசோட்",
    "ఎపిసోడ్", "エピソード", "第話", "話", "第回", "第集", "第话", "集", "第", "화", "제화", "회", "에피소드", "الحلقة", "حلقة",
    "الحلقةرقم", "episodi", "epizoda", "епизод", "епизода", "epizóda", "capítol", "kapitulua", "atala"}


def tmdb_code(locale):
    return TMDB_CODE.get(locale, locale)


def base(locale):
    return locale.split("-")[0]


def _without_number(text):
    t = unicodedata.normalize("NFC", text or "").lower()
    return "".join(c for c in t if not c.isdigit() and not c.isspace() and unicodedata.category(c)[0] not in "PSC")


def episode_word(text):
    """'episode' for 'Episode 3', '集' for '第 1 集' ...; '' when the text is anything else."""
    if not re.search(r"\d", text or ""):
        return ""
    rest = _without_number(text)
    return rest if rest in EPISODE_WORDS else ""


# "No title" typed by the source where the title should be
UNTITLED = {"untitled", "no title", "senza titolo", "ohne titel", "sin título", "sem título", "sans titre", "bez tytułu",
            "без названия", "без назви", "بدون عنوان", "無題", "无题"}


def is_generic(text):
    """True for an episode number, "Untitled" or bare punctuation instead of a title, in any language."""
    if (text or "").strip(" .()[]").lower() in UNTITLED:
        return True
    if not re.search(r"\w", text or ""):
        return True
    return bool(re.search(r"\d", text)) and (not _without_number(text) or bool(episode_word(text)))


def clean(text, overview=False):
    t = unicodedata.normalize("NFC", str(text or ""))
    t = INVISIBLE.sub("", t).replace("\r\n", "\n").replace("\r", "\n")
    if overview:
        t = LEAD_TAG.sub("", t)
    t = "\n".join(re.sub(r"[ \t]+", " ", ln).strip() for ln in t.split("\n"))
    t = "\n".join(MOVED_MARK.sub(r"\2\1", ln) for ln in t.split("\n"))
    t = re.sub(r"\n{3,}", "\n\n", t).strip()
    return "" if URL.search(t) else t


# El Santa negro" / "Coqueteo inverso" / "Intercambio de regalos: the source lost the outer quotes
CUT_QUOTES = re.compile(r'^[^"\s][^"]*"\s*[/|,&]\s*"(?:[^"]+"\s*[/|,&]\s*")*[^"]*[^"\s]$')


def usable_title(text):
    t = clean(text).replace("\n", " ")
    if CUT_QUOTES.match(t):
        t = '"%s"' % t
    return "" if is_generic(t) or len(t) > 250 else t


CJK = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]")


def usable_overview(text, title=""):
    t = clean(text, overview=True)
    if len(t) < (8 if CJK.search(t) else 20) or t == clean(title):
        return ""
    if 380 <= len(t) <= 402 and t.endswith(("...", "…")):
        return ""  # Crunchyroll cuts its search-engine text at ~395 characters
    return t


def detect(text):
    import py3langid
    return py3langid.classify(text)[0]


# Languages with a script of their own: counting letters is surer than a statistical guess, which
# calls some Chinese "wuu" and gets very short texts wrong.
SCRIPTS = {"th": "\u0e00-\u0e7f", "ko": "\uac00-\ud7af\u1100-\u11ff", "he": "\u0590-\u05ff", "el": "\u0370-\u03ff",
           "ta": "\u0b80-\u0bff", "te": "\u0c00-\u0c7f", "zh": "\u3400-\u9fff", "ja": "\u3040-\u30ff\u3400-\u9fff"}
SHARED_SCRIPTS = {"ru": "\u0400-\u04ff", "uk": "\u0400-\u04ff", "bg": "\u0400-\u04ff", "ar": "\u0600-\u06ff", "hi": "\u0900-\u097f"}
KANA = re.compile("[\u3040-\u30fa\u30fd-\u30ff]")


def _script_share(chars, text):
    """Share of the letters (and vowel signs) of a text that belong to a script."""
    letters = [c for c in text if unicodedata.category(c)[0] in "LM"]
    return len(re.findall("[%s]" % chars, "".join(letters))) / len(letters) if letters else 0.0


def looks_like(locale, text):
    b = base(locale)
    if b in SCRIPTS and _script_share(SCRIPTS[b], text) >= 0.5 and (b not in ("zh", "ja") or bool(KANA.search(text)) == (b == "ja")):
        return True
    # Chinese with many Latin names (WWE, for one) is below that share, and the detector calls it "yue".
    if b == "zh" and not KANA.search(text) and len(re.findall("[%s]" % SCRIPTS["zh"], text)) >= 4:
        return True
    return detect(text) in ACCEPT.get(b, {b})


# Languages the detector tells apart surely enough to call a whole paragraph "in another language".
# Close relatives (Galician, Aragonese, Extremaduran ...) are left out: it mistakes good Spanish for them.
SURE = {"en", "es", "pt", "fr", "de", "it", "pl", "tr", "nl", "sv", "fi", "hu", "ro", "ru", "vi", "ar"}


def wrong_language(locale, text):
    """A single text the source stored under the wrong language (a Portuguese summary in the Spanish list).

    Only when the whole text and both of its halves read as one and the same other language."""
    if len(text) < 80 or looks_like(locale, text):
        return False
    words = text.split()
    half = len(words) // 2
    found = {detect(x) for x in (text, " ".join(words[:half]), " ".join(words[half:]))}
    return len(found) == 1 and found <= SURE - ACCEPT.get(base(locale), {base(locale)})


def _drop_sibling_answers(texts, twin):
    """The source answers with the sibling language (pt-BR for pt-PT) for each item it does not have.

    When nine of ten overviews are the sibling's, those items are such answers and not this language's text.
    With fewer, equal texts are simply the same in both (an editor adapted only what differs)."""
    have = [i for i, v in texts.items() if v[1]]
    same = {i for i in have if twin.get(i, ("", ""))[1] == texts[i][1]}
    if len(same) < 0.9 * len(have):
        return texts
    return {i: v if i not in same else ("" if v[0] == twin[i][0] else v[0], "") for i, v in texts.items()}


def _changed_words(english, title):
    """The words of a title that are not in the English title (a translated "Part 1" -> "1 часть")."""
    import difflib
    ew, tw = clean(english).split(), title.split()
    out = []
    for op, _, _, j1, j2 in difflib.SequenceMatcher(None, [w.casefold() for w in ew], [w.casefold() for w in tw]).get_opcodes():
        if op != "equal":
            out += tw[j1:j2]
    return " ".join(out)


# Words a source puts in titles of a language that has no overviews: "Part 1" -> "1. dio", "Pilot" -> "Rintis".
# Short, so the detector does not recognise them; only words that are not English.
TITLE_WORDS = {
    "hr": {"dio", "epizoda", "epizode"}, "sr": {"deo", "epizoda"}, "bs": {"dio", "epizoda"},
    "ms": {"bahagian", "rintis", "episod"}, "id": {"bagian"}, "tl": {"bahagi"}, "fil": {"bahagi"},
    "sl": {"del"}, "cs": {"část"}, "sk": {"časť"}, "pl": {"część"}, "nl": {"deel"}, "de": {"teil"},
    "da": {"del"}, "nb": {"del"}, "no": {"del"}, "sv": {"del"}, "fi": {"osa"}, "hu": {"rész"},
    "ro": {"partea"}, "tr": {"kısım", "bölüm"}, "vi": {"phần"}, "it": {"parte"}, "es": {"parte"},
    "pt": {"parte"}, "fr": {"partie"}, "ca": {"part"}, "et": {"osa"}, "lt": {"dalis"}, "lv": {"daļa"},
}


def _titles_only(loc, texts, raw, detector):
    """Titles of a language that has translated titles but no overview of its own ({} when not sure).

    The source answers with another language when it has nothing, so the titles must not be another
    language's answer and must read as this language. Often only a part of the title is translated
    ("Style Queen: ...: Part 1" -> "...: 1 часть"), so what decides is the part that differs from English."""
    b = base(loc)
    titles = {i: t for i, (t, _) in texts.items() if t}
    others = {}
    for m, items in raw.items():
        if m != DEFAULT and base(m) != b and loc != EN:  # every language may answer with the English title
            for i, v in items.items():
                others.setdefault(i, set()).add(clean(v[0]).casefold())
    own = {i: t for i, t in titles.items() if t.casefold() not in others.get(i, ())}
    if len(own) * 2 < len(titles):
        return {}
    chars = SCRIPTS.get(b) or SHARED_SCRIPTS.get(b)
    if chars:
        own = {i: t for i, t in own.items() if re.search("[%s]" % chars, t)}
    if not own:
        return {}
    en = raw.get(EN) or {}
    changed = {i: _changed_words((en.get(i) or ("", ""))[0], t) or t for i, t in own.items()}
    if chars:  # the translated part itself must be in this script, not only a name elsewhere in the title
        own = {i: t for i, t in own.items() if re.search("[%s]" % chars, changed[i])}
        if not own:
            return {}
    sample = "\n".join(changed[i] for i in list(own)[:40])
    letters = sum(1 for c in sample if unicodedata.category(c)[0] in "LM")
    if chars:
        return own if letters >= 3 else {}
    whole = "\n".join(list(own.values())[:40])
    if len(own) >= 3 and len(whole) >= 40 and detector(loc, whole):
        return own
    if letters >= 6 and detector(loc, sample):
        return own
    words = [w.strip("()[]{}.,:;!?\"'").casefold() for w in sample.split()]
    words = [w for w in words if w and not w.isdigit()]
    known = TITLE_WORDS.get(b, set())
    return own if words and known and sum(w in known for w in words) * 2 >= len(words) else {}


def genuine_texts(raw, detector=looks_like):
    """raw = {locale: {item_id: (title, overview)}}; must contain EN and DEFAULT when available.

    Returns ({locale: {item_id: (title, overview)}}, {locale: reason it was dropped}).
    A language counts as provided when at least one overview is really its own, or when its titles are."""
    en, default = raw.get(EN) or {}, raw.get(DEFAULT) or {}
    out, dropped, owner = {}, {}, {}
    for loc, items in raw.items():
        if loc == DEFAULT:
            continue
        b, texts = base(loc), {}
        same_as_default = bool(default) and all(items.get(i) == v for i, v in default.items())
        for i, (title, ov) in items.items():
            t, o = usable_title(title), usable_overview(ov, title)
            en_t, en_o = en.get(i) or ("", "")
            de_t, de_o = default.get(i) or ("", "")
            if loc != EN:
                if o and (o == usable_overview(en_o, en_t)):
                    o = ""
                if t and t.casefold() == clean(en_t).casefold():
                    t = ""  # the source answers the English title when it has none
            if o and owner.get((i, o), b) != b:
                o = ""  # same text already belongs to another language
            texts[i] = (t, o)
        own = {i: o for i, (_, o) in texts.items() if o}
        if not own:
            titles = _titles_only(loc, texts, raw, detector)
            if not titles:
                dropped[loc] = "no text of its own"
            elif any(all(out[m].get(i, ("", ""))[0] == t for i, t in titles.items()) for m in out if base(m) == b):
                dropped[loc] = "copy of the sibling language"
            else:
                out[loc] = {i: (t, "") for i, t in titles.items()}
            continue
        sample = "\n".join(list(own.values())[:12])[:4000]
        if not detector(loc, sample):
            dropped[loc] = "same as the default answer" if same_as_default else "text is in another language"
            continue
        twins = [m for m in out if base(m) == b]
        copied = [m for m in twins if all(out[m].get(i, ("", ""))[1] == o for i, o in own.items())]
        if copied:
            # The overviews are the sibling's, but the titles can be this language's own
            # (pt-PT titles translated where pt-BR kept the English ones, zh-HK titles unlike zh-TW).
            chars = SCRIPTS.get(b) or SHARED_SCRIPTS.get(b)
            titles = {i: t for i, (t, _) in texts.items()
                      if t and (not chars or re.search("[%s]" % chars, t)) and all(clean(t).replace("\u00a0", " ") != clean(out[m].get(i, ("", ""))[0]).replace("\u00a0", " ")
                                   for m in copied)}
            if titles:
                out[loc] = {i: (t, "") for i, t in titles.items()}
            else:
                dropped[loc] = "copy of the sibling language"
            continue
        for i, o in own.items():
            if wrong_language(loc, o):
                texts[i] = (texts[i][0], "")
        if loc != EN:  # single untranslated items inside a translated show
            for i, o in own.items():
                if len(o) >= 80 and not detector(loc, o) and detector(EN, o):
                    texts[i] = (texts[i][0], "")
        for i, (_, o) in texts.items():
            if o:
                owner.setdefault((i, o), b)
        for m in twins:
            texts = _drop_sibling_answers(texts, out[m])
        out[loc] = {i: v for i, v in texts.items() if v[0] or v[1]}
    return out, dropped
