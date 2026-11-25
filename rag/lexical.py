"""BM25 lexical ranker with Snowball stemming (search plan S2, SD1, SD6).

Pure Python: no embedder, no model and no database. Clause numbers and amounts are kept whole
and are never stemmed or removed.
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter
from collections.abc import Sequence

import snowballstemmer

K1 = 1.2
B = 0.75
TOKEN = re.compile(r"\d+(?:[.,]\d+)+|[^\W_]+", re.UNICODE)  # keeps "4.2" and "1.000.000" whole
_NUMBER = re.compile(r"\d+(?:[.,]\d+)+")

# Function words only (SD6). No tender or domain words, no word that is a content word in the
# other language, nothing with a digit.
_NL_STOP = frozenset(
    [
        "de",
        "het",
        "een",
        "en",
        "of",
        "maar",
        "dat",
        "dit",
        "deze",
        "te",
        "in",
        "aan",
        "voor",
        "om",
        "bij",
        "uit",
        "naar",
        "als",
        "dan",
        "ook",
        "niet",
        "geen",
        "wel",
        "nog",
        "zijn",
        "is",
        "was",
        "waren",
        "wordt",
        "worden",
        "werd",
        "werden",
        "ik",
        "je",
        "u",
        "wij",
        "we",
        "jullie",
        "ze",
        "hij",
        "zij",
        "hun",
        "haar",
        "ons",
        "uw",
        "mijn",
        "wat",
        "wie",
        "waar",
    ]
)
_EN_STOP = frozenset(
    [
        "the",
        "a",
        "an",
        "and",
        "or",
        "but",
        "that",
        "this",
        "those",
        "there",
        "to",
        "of",
        "in",
        "on",
        "by",
        "for",
        "with",
        "from",
        "into",
        "than",
        "then",
        "also",
        "not",
        "no",
        "be",
        "is",
        "was",
        "were",
        "being",
        "has",
        "had",
        "do",
        "does",
        "did",
        "will",
        "would",
        "shall",
        "should",
        "may",
        "might",
        "can",
        "could",
        "its",
        "they",
        "them",
        "their",
        "we",
        "our",
        "you",
        "your",
        "he",
        "she",
        "his",
        "her",
        "i",
        "who",
        "what",
        "which",
        "where",
        "when",
        "how",
    ]
)
# Domain abbreviations that look like function words (such as IT) are never stop words.
STOP_WORDS: frozenset[str] = _NL_STOP | _EN_STOP

_STEMMERS = {
    "nl": snowballstemmer.stemmer("dutch"),
    "en": snowballstemmer.stemmer("english"),
}


def _tokens(text: str) -> list[str]:
    return TOKEN.findall(unicodedata.normalize("NFKC", text).casefold())


def _expand(tokens: Sequence[str], languages: Sequence[str]) -> list[str]:
    out: list[str] = []
    for token in tokens:
        if _NUMBER.fullmatch(token):
            out.append(token)
            continue
        if token in STOP_WORDS:
            continue
        forms = dict.fromkeys([token, *(_STEMMERS[lang].stemWord(token) for lang in languages)])
        out.extend(forms)
    return out


def terms(text: str, language: str | None) -> list[str]:
    """Index terms: each token and its stem(s). "nl"/"en" one stem, None both, other none."""
    if language in ("nl", "en"):
        languages: tuple[str, ...] = (language,)
    elif language is None:
        languages = ("nl", "en")
    else:
        languages = ()
    return _expand(_tokens(text), languages)


def query_terms(query: str) -> list[str]:
    """Query terms: each token, its Dutch stem and its English stem."""
    return _expand(_tokens(query), ("nl", "en"))


class Bm25:
    def __init__(self, docs: Sequence[Sequence[str]]) -> None:
        self._tf = [Counter(doc) for doc in docs]
        self._len = [len(doc) for doc in docs]
        self._n = len(docs)
        self._avg = (sum(self._len) / self._n) if self._n else 0.0
        df: Counter[str] = Counter()
        for tf in self._tf:
            df.update(tf.keys())
        self._idf = {t: math.log(1 + (self._n - n + 0.5) / (n + 0.5)) for t, n in df.items()}

    def scores(self, query: Sequence[str]) -> list[float]:
        result = [0.0] * self._n
        unique = list(dict.fromkeys(query))
        for i, tf in enumerate(self._tf):
            norm = K1 * (1 - B + B * self._len[i] / self._avg) if self._avg else K1
            for term in unique:
                f = tf.get(term)
                if f:
                    result[i] += self._idf[term] * f * (K1 + 1) / (f + norm)
        return result
