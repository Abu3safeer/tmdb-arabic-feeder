"""Text cleaning rules (TMDB Contribution Bible friendly)."""
import re
import unicodedata

BIDI_CHARS = re.compile("[\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]")
URL_RE = re.compile(r"(https?://\S+|www\.\S+)", re.IGNORECASE)
ARABIC_LETTER = re.compile(r"[\u0600-\u06FF\u0750-\u077F\u08A0-\u08FF\uFB50-\uFDFF\uFE70-\uFEFF]")
LATIN_LETTER = re.compile(r"[A-Za-z]")
# Promo tags in brackets/parentheses or as a leading/trailing word.
PROMO_WORDS = [
    "جديد", "حصري", "حصريا", "حصرياً", "عرض أول", "العرض الأول", "مدبلج", "مترجم", "مباشر",
    "new", "exclusive", "premiere", "simulcast", "dub", "dubbed", "sub", "subbed", "uncut",
]
_promo_alt = "|".join(re.escape(w) for w in sorted(PROMO_WORDS, key=len, reverse=True))
BRACKET_PROMO = re.compile(r"[\(\[\{【]\s*(?:%s)\s*[\)\]\}】]" % _promo_alt, re.IGNORECASE)
EDGE_PROMO = re.compile(r"^(?:(?:%s)\s*[:\-–|!]+\s*)+|(?:\s*[\-–|]\s*(?:%s))+[!.]*$" % (_promo_alt, _promo_alt), re.IGNORECASE)
GENERIC_TITLE = re.compile(r"^\s*(?:ال)?(?:حلقة|حلقه|episode|ep\.?|e)\s*(?:رقم\s*)?[\d\u0660-\u0669]+(?:\s*[:\-–]\s*)?\s*$", re.IGNORECASE)


def clean_text(text):
    """Normalise whitespace, drop bidi controls, URLs and obvious promo tags. Keeps wording intact."""
    if not text:
        return ""
    t = unicodedata.normalize("NFC", str(text))
    t = BIDI_CHARS.sub("", t)
    t = URL_RE.sub("", t)
    t = BRACKET_PROMO.sub("", t)
    t = t.replace("\r\n", "\n").replace("\r", "\n")
    lines = [re.sub(r"[ \t\u00a0]+", " ", ln).strip() for ln in t.split("\n")]
    t = "\n".join(ln for ln in lines if ln)
    prev = None
    while prev != t:
        prev = t
        t = EDGE_PROMO.sub("", t).strip()
    t = re.sub(r"\s+([،,.!؟?:؛])", r"\1", t)
    return t.strip()


def arabic_ratio(text):
    ar = len(ARABIC_LETTER.findall(text or ""))
    la = len(LATIN_LETTER.findall(text or ""))
    total = ar + la
    return 0.0 if total == 0 else ar / total


def is_arabic(text, min_ratio=0.6):
    return bool(text) and arabic_ratio(text) >= min_ratio


def is_generic_title(text):
    return bool(GENERIC_TITLE.match(text or ""))


def usable_title(raw):
    t = clean_text(raw)
    if not t or is_generic_title(t) or not is_arabic(t):
        return ""
    return t


def usable_overview(raw):
    t = clean_text(raw)
    if not t or len(t) < 15 or not is_arabic(t):
        return ""
    return t


def normalize_name(name):
    """For comparing show titles: lowercase, no punctuation/season noise."""
    t = unicodedata.normalize("NFKD", (name or "")).lower()
    t = "".join(c for c in t if not unicodedata.combining(c))
    t = re.sub(r"\((?:19|20)\d{2}\)", " ", t)
    t = re.sub(r"\b(?:season|part|cour)\s*\d+\b", " ", t)
    t = re.sub(r"\b(?:the animation|tv anime|anime)\b", " ", t)
    t = re.sub(r"[^\w\u0600-\u06FF]+", " ", t)
    return re.sub(r"\s+", " ", t).strip()
