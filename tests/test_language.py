"""Tests for ingest/language.py (D6).

All tests use in-memory ExtractedPage objects — no file I/O, no network.
"""

from __future__ import annotations

from ingest.extract_text import ExtractedPage
from ingest.language import MIN_HITS, detect_language


def _page(text: str, page_no: int = 1) -> ExtractedPage:
    return ExtractedPage(page_no=page_no, page_label=None, text=text, has_table=False)


# ---------------------------------------------------------------------------
# (a) Dutch paragraph → "nl"
# ---------------------------------------------------------------------------

DUTCH_TEXT = """\
De aanbesteding betreft de levering van een dataplatform voor de opdrachtgever.
De inschrijving dient te worden ingediend voor de sluitingsdatum.
De gunning vindt plaats op basis van de leidraad en de eisen die zijn beschreven.
De opdrachtgever beoordeelt de offertes aan de hand van de gestelde criteria.
Het bestek wordt gepubliceerd en de inschrijver dient aan alle eisen te voldoen.
De percelen worden apart aanbesteed en voor elk perceel wordt een inschrijving verwacht.
Dit document bevat de eisen en de voorwaarden voor de aanbesteding.
De opdrachtgever heeft het recht om de inschrijving te weigeren.
Voor vragen over het bestek kunt u contact opnemen met de opdrachtgever.
De aanbesteding is niet openbaar en wordt alleen uitgebracht aan geselecteerde inschrijvers.
"""


def test_dutch_paragraph_returns_nl() -> None:
    pages = [_page(DUTCH_TEXT)]
    result = detect_language(pages)
    assert result == "nl", f"expected 'nl', got {result!r}"


# ---------------------------------------------------------------------------
# (b) English paragraph → "en"
# ---------------------------------------------------------------------------

ENGLISH_TEXT = """\
This procurement notice sets out the requirements for the tender submission.
The contracting authority will evaluate all compliant bids against the criteria.
Tenderers shall submit their proposals before the deadline stated in the notice.
The contract will be awarded to the bidder which meets all the requirements.
The evaluation of the tender will be based on the specification provided.
The contracting authority may reject any submission that does not comply with the requirements.
The award criteria are detailed in the tender specification and the notice.
All tenderers must ensure their submission is compliant with the contract requirements.
The authority will not accept bids from tenderers that have not been pre-qualified.
The notice includes criteria for the evaluation of the contract award decision.
"""


def test_english_paragraph_returns_en() -> None:
    pages = [_page(ENGLISH_TEXT)]
    result = detect_language(pages)
    assert result == "en", f"expected 'en', got {result!r}"


# ---------------------------------------------------------------------------
# (c) 50/50 bilingual page → "other"
# ---------------------------------------------------------------------------

# Equal mix: enough hits for both languages, neither 2× the other.
BILINGUAL_TEXT = """\
De aanbesteding betreft de levering van een dataplatform.
The procurement notice sets out the requirements for the tender.
De inschrijving dient te worden ingediend voor de sluitingsdatum.
The contracting authority shall evaluate all compliant submissions.
De opdrachtgever beoordeelt de offertes aan de hand van de eisen.
Tenderers must submit their bids before the deadline in the notice.
De gunning vindt plaats op basis van de leidraad en het bestek.
The contract will be awarded to the bidder which meets the requirements.
De inschrijver dient aan alle eisen van het perceel te voldoen.
The tender specification and award criteria are detailed in the notice.
"""


def test_bilingual_page_returns_other() -> None:
    pages = [_page(BILINGUAL_TEXT)]
    result = detect_language(pages)
    assert result == "other", f"expected 'other', got {result!r}"


# ---------------------------------------------------------------------------
# (d) Page of numbers and a price table → None (total hits == 0)
# ---------------------------------------------------------------------------

# Only digits, punctuation, currency symbols and words not in either list.
NUMBER_TEXT = """\
123 456 789
1.200,00 EUR
99,9% 42 3.500
2026-03-15 00:00:00
€ 450.000
item 1: 2.500
item 2: 7.800
item 3: 12.345
subtotal: 22.645
btw 21%: 4.755,45
totaal: 27.400,45
ref: TN-2026-XYZ-001
"""


def test_numbers_and_price_table_returns_none() -> None:
    pages = [_page(NUMBER_TEXT)]
    result = detect_language(pages)
    # Require that no hits were found at all, not just below MIN_HITS.
    # (The number text must not contain any token from NL_WORDS or EN_WORDS.)
    from ingest.language import _TOKEN_RE, EN_WORDS, NL_WORDS

    tokens = _TOKEN_RE.findall(NUMBER_TEXT.lower())
    nl_hits = sum(1 for t in tokens if t in NL_WORDS)
    en_hits = sum(1 for t in tokens if t in EN_WORDS)
    assert nl_hits + en_hits == 0, (
        f"total hits should be 0 but got nl={nl_hits} en={en_hits}; "
        f"offending tokens: {[t for t in tokens if t in NL_WORDS | EN_WORDS]}"
    )
    assert result is None, f"expected None, got {result!r}"


# ---------------------------------------------------------------------------
# (e) German paragraph → "other"
# ---------------------------------------------------------------------------

GERMAN_TEXT = """\
Diese Ausschreibung betrifft die Lieferung eines Datenverarbeitungssystems.
Der Auftraggeber verlangt die Einreichung eines Angebots bis zum Stichtag.
Die Vergabe erfolgt auf der Grundlage der Bewertungskriterien.
Bieter müssen alle Anforderungen erfüllen und ihre Unterlagen fristgerecht einreichen.
Die Auftragsvergabe wird nach den Kriterien des wirtschaftlichsten Angebots bewertet.
Der Vertrag wird dem Bieter erteilt, der die Anforderungen am besten erfüllt.
Alle Bieter müssen eine vollständige Dokumentation mit ihrem Angebot einreichen.
Die Ausschreibungsunterlagen sind auf der Vergabeplattform verfügbar.
Anfragen zu den Anforderungen sind schriftlich an den Auftraggeber zu richten.
Der Auftraggeber behält sich das Recht vor, die Ausschreibung zu widerrufen.
"""


def test_german_paragraph_returns_other() -> None:
    pages = [_page(GERMAN_TEXT)]
    result = detect_language(pages)
    assert result == "other", f"expected 'other', got {result!r}"


# ---------------------------------------------------------------------------
# Edge cases
# ---------------------------------------------------------------------------


def test_empty_pages_returns_none() -> None:
    assert detect_language([]) is None


def test_blank_text_returns_none() -> None:
    pages = [_page("   \n\t  "), _page("")]
    assert detect_language(pages) is None


def test_min_hits_boundary_nl() -> None:
    """Exactly MIN_HITS Dutch hits and 0 English hits → "nl"."""
    # Use words that are exclusively in NL_WORDS.
    nl_words = ["aanbesteding", "inschrijving", "opdrachtgever", "eisen", "leidraad"]
    # Repeat enough times to get exactly MIN_HITS tokens.
    tokens: list[str] = []
    for word in nl_words * 10:
        if len(tokens) >= MIN_HITS:
            break
        tokens.append(word)
    text = " ".join(tokens[:MIN_HITS])
    pages = [_page(text)]
    assert detect_language(pages) == "nl"
