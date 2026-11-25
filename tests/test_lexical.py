from __future__ import annotations

from rag.lexical import K1, STOP_WORDS, Bm25, query_terms, terms


def test_terms_nl_stems_and_removes_stop_words() -> None:
    result = terms("Gunningscriteria en wegingen", "nl")
    assert "gunningscriteria" in result
    assert "weeg" in result
    assert "en" not in result


def test_clause_number_and_amount_kept() -> None:
    assert "4.2" in terms("artikel 4.2", "nl")
    assert "1.000.000" in terms("EUR 1.000.000", "nl")
    assert "1.000.000" in query_terms("EUR 1.000.000")


def test_query_stem_matches_document() -> None:
    bm = Bm25([terms("eis", "nl"), terms("andere tekst", "nl")])
    assert bm.scores(query_terms("eisen"))[0] > 0


def test_weging_matches_wegingen() -> None:
    for language in ("nl", None):
        bm = Bm25([terms("Gunningscriteria en wegingen", language)])
        assert bm.scores(query_terms("weging"))[0] > 0


def test_language_stems() -> None:
    both = terms("weging", None)
    assert "weeg" in both and "weging" in both
    assert "wege" in both  # English stem
    other = terms("wegingen", "other")
    assert other == ["wegingen"]
    assert "weeg" not in terms("wegingen", "en")


def test_stop_words() -> None:
    assert {"en", "de", "the", "and"} <= STOP_WORDS
    assert not STOP_WORDS & {"gunning", "eis", "aanbesteding", "requirement"}
    assert not any(any(c.isdigit() for c in w) for w in STOP_WORDS)


def test_no_duplicate_for_identical_stem() -> None:
    assert terms("eis", "nl") == ["eis"]
    assert terms("tender", "other") == ["tender"]


def test_rare_term_ranks_first() -> None:
    docs = [
        terms("de borg en garantie", "nl"),
        terms("tender tender tender", "nl"),
        terms("tender", "nl"),
    ]
    scores = Bm25(docs).scores(query_terms("tender garantie"))
    assert scores.index(max(scores)) == 0


def test_saturation() -> None:
    long = ["term"] * 50
    short = ["term"]
    s_long, s_short = Bm25([long, short, ["x"]]).scores(["term"])[:2]
    idf_bound = Bm25([["term"], ["x"], ["y"]]).scores(["term"])[0]
    assert s_long < idf_bound * (K1 + 1) / 1  # bounded by (K1+1) * idf
    assert s_long < 3 * s_short


def test_empty_query_all_zero() -> None:
    assert Bm25([["a"], ["b"]]).scores([]) == [0.0, 0.0]
    assert Bm25([]).scores(["a"]) == []


def test_no_cross_language_content_words_in_stop_words() -> None:
    leaked = {"die", "van", "met", "door", "over", "hem", "hoe", "op", "er", "al"}
    leaked |= {"as", "been", "are", "it", "tot", "at", "these", "have"}
    assert not STOP_WORDS & leaked
    assert "van" in terms("the van were met", "en")


def test_it_is_kept() -> None:
    assert "it" in terms("IT-dienstverlening", "nl")
    assert "it" in query_terms("IT")
