"""Language detection for tender documents (docs/plans/documents.md D6).

Scores the first SAMPLE_CHARS characters of all pages against curated word lists
for Dutch and English.  Returns "nl", "en", "other", or None.

No words appear in both lists; shared words like "in", "is", "op", "data",
"service", "als", "al", "het" (also English article archaic) have been excluded.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Literal

from ingest.extract_text import ExtractedPage

SAMPLE_CHARS = 20_000
MIN_HITS = 20

# ~40 frequent Dutch function words and tender-specific terms.
# Shared / ambiguous words excluded: in, is, op, data, service, als, ook (can appear in EN).
NL_WORDS: frozenset[str] = frozenset(
    {
        # function words
        "de",
        "het",
        "een",
        "en",
        "van",
        "met",
        "voor",
        "niet",
        "wordt",
        "zijn",
        "ook",
        "aan",
        "bij",
        "dat",
        "die",
        "dit",
        "maar",
        "om",
        "uit",
        "over",
        "naar",
        "worden",
        "heeft",
        "deze",
        # tender-specific Dutch terms
        "aanbesteding",
        "inschrijving",
        "opdrachtgever",
        "eisen",
        "leidraad",
        "gunning",
        "offertes",
        "perceel",
        "bestek",
        "inschrijver",
    }
)

# ~40 frequent English function words and tender-specific terms.
# Shared / ambiguous words excluded: in, is, on, data, service, or, to, be, by.
EN_WORDS: frozenset[str] = frozenset(
    {
        # function words
        "the",
        "and",
        "of",
        "for",
        "with",
        "that",
        "this",
        "are",
        "not",
        "from",
        "have",
        "which",
        "will",
        "their",
        "been",
        "were",
        "they",
        "has",
        "its",
        "also",
        "must",
        "may",
        # tender-specific English terms
        "shall",
        "tender",
        "contract",
        "requirements",
        "bidder",
        "procurement",
        "contracting",
        "authority",
        "submission",
        "evaluation",
        "criteria",
        "award",
        "notice",
        "specification",
        "tenderer",
        "compliant",
    }
)

_TOKEN_RE = re.compile(r"[a-z]+")


def detect_language(
    pages: Sequence[ExtractedPage],
) -> Literal["nl", "en", "other"] | None:
    """Detect the language of a document from its page texts.

    Lower-case word tokens from the first SAMPLE_CHARS characters of all pages
    concatenated are scored against NL_WORDS and EN_WORDS.

    Returns:
        "nl"    when NL hits >= MIN_HITS and NL hits >= 2 * EN hits
        "en"    when EN hits >= MIN_HITS and EN hits >= 2 * NL hits
        "other" when total hits > 0 but neither language wins
        None    when total hits == 0 (empty, scanned, unsupported or non-alphabetic)
    """
    combined = " ".join(page.text for page in pages)[:SAMPLE_CHARS]
    tokens = _TOKEN_RE.findall(combined.lower())

    nl_hits = sum(1 for t in tokens if t in NL_WORDS)
    en_hits = sum(1 for t in tokens if t in EN_WORDS)
    total = nl_hits + en_hits

    if total == 0:
        return None
    if nl_hits >= MIN_HITS and nl_hits >= 2 * en_hits:
        return "nl"
    if en_hits >= MIN_HITS and en_hits >= 2 * nl_hits:
        return "en"
    return "other"
