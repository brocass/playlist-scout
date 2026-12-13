"""Name/title normalisation and fuzzy matching.

The library filenames are ``Artist - Title.mp4`` and YouTube titles are
``Artist - Title (Official Video) [HD]``. Everything here exists to make
those two agree.
"""
import difflib
import re
import unicodedata

_BRACKETS = re.compile(r"[\(\[\{][^\)\]\}]*[\)\]\}]")
_NON_WORD = re.compile(r"[^\w\s]")
_WS = re.compile(r"\s+")

STOP_WORDS = {
    "official", "video", "music", "audio", "lyrics", "lyric", "hd", "hq",
    "4k", "mv", "clip", "remaster", "remastered", "explicit", "visualizer",
    "visualiser", "song", "full", "version", "edit", "original", "extended",
    "radio", "audioonly", "sound",
}

_SEPARATORS = (" - ", " – ", " — ", " -", "- ", " | ")


def clean_text(value: str) -> str:
    text = unicodedata.normalize("NFKD", value or "")
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = text.replace("&", " and ").replace("’", "'").replace("‘", "'")
    return text.lower()


def _strip_brackets(text: str) -> str:
    previous = None
    while previous != text:
        previous = text
        text = _BRACKETS.sub(" ", text)
    return text


def norm_artist(name: str) -> str:
    text = clean_text(name)
    text = re.sub(r"^\s*the\s+", "", text)
    text = re.sub(r"\s*-\s*topic\s*$", "", text)
    text = re.sub(r"\s*(vevo|official)\s*$", "", text)
    text = _NON_WORD.sub(" ", text)
    return _WS.sub(" ", text).strip()


def norm_title(title: str) -> str:
    text = clean_text(title)
    text = _strip_brackets(text)
    text = re.sub(r"\b(feat|ft|featuring)\b.*$", " ", text)
    text = text.replace("/", " ")
    text = _NON_WORD.sub(" ", text)
    tokens = [t for t in text.split() if t not in STOP_WORDS]
    return " ".join(tokens)


def split_artist_title(title: str):
    """Split ``Artist - Title`` into its parts, or return None."""
    for sep in _SEPARATORS:
        if sep in title:
            left, right = title.split(sep, 1)
            if left.strip() and right.strip():
                return left.strip(), right.strip()
    return None


def similarity(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    return difflib.SequenceMatcher(None, a, b).ratio()


def token_overlap(a: str, b: str) -> float:
    left, right = set(a.split()), set(b.split())
    if not left or not right:
        return 0.0
    return len(left & right) / len(left | right)


def best_match(artist_norm: str, cand_title: str, candidates, threshold: float = 0.84):
    """Pick the best local title for a candidate video.

    ``candidates`` is a list of ``(title_norm, payload)``. Returns
    ``(payload, score)`` or ``None``.
    """
    variants = []
    parts = split_artist_title(cand_title)
    if parts:
        left, right = parts
        if similarity(norm_artist(left), artist_norm) >= 0.7:
            variants.append(norm_title(right))
    variants.append(norm_title(cand_title))

    best = None
    for title_norm, payload in candidates:
        for variant in variants:
            score = max(similarity(variant, title_norm),
                        token_overlap(variant, title_norm))
            if best is None or score > best[1]:
                best = (payload, score)
    if best and best[1] >= threshold:
        return best
    return None


def mentions_artist(title: str, artist_norm: str) -> bool:
    """True when a video title looks like it belongs to this artist."""
    if not artist_norm:
        return False
    parts = split_artist_title(title)
    if parts and similarity(norm_artist(parts[0]), artist_norm) >= 0.85:
        return True
    text = _NON_WORD.sub(" ", clean_text(title))
    text = _WS.sub(" ", text).strip()
    return text.startswith(artist_norm) or f" {artist_norm} " in f" {text} " and text.split()[0] in artist_norm.split()[:1]
