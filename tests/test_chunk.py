"""Tests for chunking (rag/chunk.py). Synthetic page texts and the fixture snapshot only."""

from __future__ import annotations

from dataclasses import dataclass, replace

from evals.snapshot import load_tender, open_snapshot
from pipeline.citations import PageText
from rag.chunk import (
    FIXED_OVERLAP_CHARS,
    MAX_CHARS,
    MIN_CHARS,
    TARGET_CHARS,
    _normal,
    chunk_document,
    chunk_tender,
    headings,
    running_lines,
)
from tests.evals_stubs import SNAPSHOT


@dataclass(frozen=True)
class Doc:
    pages: tuple[PageText, ...]
    document_id: int = 1
    filename: str = "doc.pdf"
    published_at: str | None = None
    doc_type: str = "guideline"
    is_current: bool = True
    extraction_status: str = "ok"
    page_kind: str | None = "page"
    language: str | None = "nl"


@dataclass(frozen=True)
class Docs:
    documents: tuple[Doc, ...]
    tender_id: int = 1
    documents_access: str = "tenderned"


def make(texts, **kw) -> Doc:
    return Doc(
        tuple(PageText(kw.get("document_id", 1), n, t) for n, t in enumerate(texts, 1)), **kw
    )


def body(label: str, sentences: int = 3) -> str:
    return "\n".join(
        f"{label} regel {n}: de inschrijver levert de gevraagde stukken tijdig aan."
        for n in range(sentences)
    )


def test_headings_make_chunks_with_paths_and_page_ranges():
    p1 = f"1 Inleiding\n{body('inleiding')}\n2 Procedure\n{body('procedure')}"
    p2 = f"2.1 Planning\n{body('planning', 12)}"
    p3 = (
        f"{body('planning vervolg', 4)}\n2.2 Vragen\n{body('vragen', 12)}"
        f"\n3 Gunning\n{body('g', 12)}"
    )
    chunks = chunk_document(make([p1, p2, p3]))
    paths = [c.section_path for c in chunks]
    assert "2 Procedure > 2.1 Planning" in paths
    assert "2 Procedure > 2.2 Vragen" in paths
    assert "3 Gunning" in paths
    planning = next(c for c in chunks if c.section_path.endswith("2.1 Planning"))
    assert (planning.page_start, planning.page_end) == (2, 3)
    assert [c.chunk_index for c in chunks] == list(range(len(chunks)))
    assert {c.chunk_method for c in chunks} == {"heading"}
    assert all(c.language == "nl" and c.document_id == 1 for c in chunks)


def test_running_footer_is_removed_but_the_same_sentence_in_the_body_stays():
    footer = "Aanbestedingsleidraad – Pagina {} van 12"
    sentence = "Aanbestedingsleidraad – Pagina 7 van 12"  # the exact footer, alone on a body line
    pages = [
        f"{body('a')}\n{footer.format(1)}",
        f"1 Inleiding\n{body('b')}\n{sentence}\n{body('c')}\n{footer.format(2)}",
        f"2 Procedure\n{body('d')}\n{footer.format(3)}",
    ]
    assert running_lines([PageText(1, n, t) for n, t in enumerate(pages, 1)])
    text = "\n".join(c.content for c in chunk_document(make(pages)))
    assert text.count("Pagina") == 1  # only the body line; the three page footers are gone
    assert f"\n{sentence}\n" in text


def test_heading_lines_are_never_running_lines():
    pages = [
        f"Artikel {n} Begrip\n{body('t', 8)}\nAanbestedingsleidraad Pagina {n}" for n in (1, 2, 3)
    ]
    chunks = chunk_document(make(pages))
    text = "\n".join(c.content for c in chunks)
    paths = " | ".join(c.section_path for c in chunks)
    assert all(f"Artikel {n} Begrip" in text and f"Artikel {n} Begrip" in paths for n in (1, 2, 3))
    assert "Aanbestedingsleidraad" not in text


def test_wide_sheet_header_loses_no_words():
    page = "Kolom " * 200 + "Laatstekolom\nR1 | kort\nR2 | " + "woord " * 400
    chunks = chunk_document(make([page], page_kind="sheet"))
    assert all(len(c.content) <= TARGET_CHARS for c in chunks)
    seen = " ".join(c.content for c in chunks)
    assert "Laatstekolom" in seen and "R1 | kort" in seen
    assert seen.count("Kolom") >= page.count("Kolom")
    assert {w for w in page.split()} <= {w for w in seen.split()}
    header = chunks[0].content.split("\n")[0]
    assert page.startswith(header) and not header.endswith(" ") and len(header) <= 400
    remainder = page.split("\n")[0][len(header) :].strip()
    rows = chunks[0].content.partition("\n")[2]
    assert rows.startswith(remainder)  # the rest of the header line, whole, as the first rows
    assert all(c.content.startswith(header + "\n") for c in chunks)


def test_page_made_only_of_running_lines_stays_in_the_page_range():
    chunks = chunk_document(make(RUNNING_ONLY_MIDDLE))
    assert len(chunks) == 1 and (chunks[0].page_start, chunks[0].page_end) == (1, 3)
    stored = {n: t for n, t in enumerate(RUNNING_ONLY_MIDDLE, 1)}
    assert split_at_page_joins_ok(chunks[0], stored)
    assert len(chunks[0].content.split("\n\n")) >= 2


def test_page_numbers_are_not_headings():
    assert headings(["12 van 40", "12 Van 40", "3 / 40", "3/40", "1 of 12", "12 15 20"]) == []
    assert headings(
        ["1 Inleiding", "2.1 Planning", "4.2 Geschiktheidseisen", "3 Éénmalige eisen"]
    ) == [
        (0, "1 Inleiding", 1),
        (1, "2.1 Planning", 2),
        (2, "4.2 Geschiktheidseisen", 2),
        (3, "3 Éénmalige eisen", 1),
    ]


def test_page_number_footers_are_dropped_and_start_no_sections():
    for form, key in (("{n} van 3", "# van #"), ("{n} / 3", "# / #")):
        pages = [f"Artikel {n} Titel{n}\n{body('w', 8)}\n" + form.format(n=n) for n in (1, 2, 3)]
        doc = make(pages)
        assert key in running_lines(list(doc.pages))
        chunks = chunk_document(doc)
        assert [c.section_path for c in chunks] == [f"Artikel {n} Titel{n}" for n in (1, 2, 3)]
        assert all(
            f"{n} van 3" not in c.content and f"{n} / 3" not in c.content
            for c in chunks
            for n in (1, 2, 3)
        )
        assert all(c.content.startswith(f"Artikel {c.page_start} Titel") for c in chunks)


def test_a_long_numbered_paragraph_is_not_a_heading():
    para = "3 Looptijd. " + "De overeenkomst loopt voor bepaalde tijd en kan worden verlengd. " * 9
    text = f"1 Inleiding\n{body('a', 6)}\n{para}\n2 Eisen\n{body('b', 6)}"
    paths = {c.section_path for c in chunk_document(make([text]))}
    assert not any("Looptijd" in p for p in paths)


def test_a_numbered_sentence_is_not_a_heading():
    line = "1. De inschrijver levert binnen tien werkdagen na gunning een plan van aanpak aan."
    assert headings([line]) == []
    assert headings(["4.2 Geschiktheidseisen", "Artikel 5 Betaling", "Bijlage A"]) == [
        (0, "4.2 Geschiktheidseisen", 2),
        (1, "Artikel 5 Betaling", 2),
        (2, "Bijlage A", 1),
    ]


def test_a_five_thousand_character_section_is_split():
    sentence = "De inschrijver beschrijft de aanpak voor de migratie. "
    paragraph = (sentence * 9).strip()
    section = "\n\n".join([paragraph] * 10)
    chunks = chunk_document(make([f"1 Inleiding\nkort\n2 Eisen\n{section}"]))
    pieces = [c for c in chunks if c.section_path == "2 Eisen"]
    assert len(section) > 4_500 and len(pieces) >= 3
    assert all(MIN_CHARS <= len(c.content) <= MAX_CHARS for c in pieces)


def test_one_long_line_is_cut_at_sentence_ends():
    line = " ".join(f"Zin {n} over de opdracht en de eisen daarbij." for n in range(150))
    pages = [f"1 Eerste\n{line}\n2 Tweede\n{body('x', 20)}"]
    chunks = chunk_document(make(pages))
    first = [c for c in chunks if c.section_path == "1 Eerste"]
    assert len(first) >= 4 and all(c.content in pages[0] for c in first)
    assert all(len(c.content) <= MAX_CHARS for c in first)


def test_no_headings_gives_fixed_windows_with_overlap():
    text = "\n".join(f"Regel {n:03d} met tekst over de opdracht en de eisen." for n in range(150))
    chunks = chunk_document(make([text]))
    assert len(chunks) > 3 and {c.chunk_method for c in chunks} == {"fixed"}
    assert all(c.section_path == "" for c in chunks)
    assert all(len(c.content) <= TARGET_CHARS for c in chunks)
    for a, b in zip(chunks, chunks[1:], strict=False):
        shared = [line for line in b.content.split("\n") if line in a.content.split("\n")]
        assert shared and sum(len(s) + 1 for s in shared) <= FIXED_OVERLAP_CHARS + 1


def test_small_sections_are_merged_with_the_next_one_of_the_same_parent():
    chunks = chunk_document(make(["1 A\nkort\n1.1 B\nook kort\n1.2 C\nnog een\n2 D\nlang\n"]))
    assert len(chunks) < 4
    assert chunks[0].content.startswith("1 A")


def test_slides_one_chunk_each_and_small_ones_merged():
    big = "Titel groot\n" + "x" * 300
    pages = ["Kop 1\nkort", "Kop 2\nook kort", big, "Laatste slide\n" + "y" * 250]
    chunks = chunk_document(make(pages, page_kind="slide"))
    assert [c.section_path for c in chunks] == ["Kop 1", "Titel groot", "Laatste slide"]
    assert (chunks[0].page_start, chunks[0].page_end) == (1, 2)
    assert chunks[1].page_start == 3


def test_sheet_chunks_repeat_the_header():
    rows = [f"R{n} | Eis {n} | Voldoet aan de gestelde norm voor onderdeel {n}" for n in range(300)]
    page = "Nr | Eis | Toelichting\n" + "\n".join(rows)
    chunks = chunk_document(make([page], page_kind="sheet"))
    assert len(chunks) > 3
    assert all(c.content.startswith("Nr | Eis | Toelichting\n") for c in chunks)
    assert all(c.section_path == "sheet 1" and len(c.content) <= TARGET_CHARS for c in chunks)
    assert sum(c.content.count("R299 |") for c in chunks) == 1


def split_at_page_joins_ok(chunk, stored: dict[int, str], sheet=False, drop=None) -> bool:
    """One part per page from page_start to page_end, each a contiguous substring of that page.

    With `drop` (the running lines of a page document) the parts are anchored to the page edges:
    a part that is followed by another must reach the page end, and a part that follows another
    must start at the page top, apart from dropped running lines and the blank lines beside them.
    """
    pages = [stored[n] for n in range(chunk.page_start, chunk.page_end + 1)]
    if sheet:
        header, _, rows = chunk.content.partition("\n")
        return header in pages[0] and (not rows or rows in pages[0])
    if len(pages) == 1:
        return chunk.content in pages[0]
    return _splits(chunk.content, pages, drop)


def _quiet(lines: list[str], drop) -> bool:
    return all(not line.strip() or _normal(line) in drop for line in lines)


def _edge_ok(part: str, page: str, first: bool, last: bool, drop) -> bool:
    """Is some occurrence of `part` in `page` anchored as its place in the chunk requires?"""
    if not part:
        return _quiet(page.split("\n"), drop)
    at = page.find(part)
    while at >= 0:
        before, after = page[:at], page[at + len(part) :]
        top = first or not before or _top_ok(before, drop)
        bottom = last or not after or _bottom_ok(after, drop)
        if top and bottom:
            return True
        at = page.find(part, at + 1)
    return False


def _top_ok(before: str, drop) -> bool:
    lines = before.split("\n")
    return (
        lines[-1] == ""
        and len(lines) > 1
        and _quiet(lines[:-1], drop)
        and (_normal(lines[-2]) in drop and bool(lines[-2].strip()))
    )


def _bottom_ok(after: str, drop) -> bool:
    lines = after.split("\n")
    return (
        lines[0] == ""
        and len(lines) > 1
        and _quiet(lines[1:], drop)
        and (bool(lines[1].strip()) and _normal(lines[1]) in drop)
    )


def _splits(content: str, pages: list[str], drop=None) -> bool:
    cuts = [i for i, ch in enumerate(content) if ch == "\n"]
    loose = drop is None

    def go(start: int, index: int) -> bool:
        page, first, last = pages[index], index == 0, index == len(pages) - 1
        if last:
            part = content[start:]
            return part in page if loose else _edge_ok(part, page, first, True, drop)
        for cut in [*cuts, len(content)]:
            if cut < start:
                continue
            part = content[start:cut]
            ok = part in page if loose else _edge_ok(part, page, first, False, drop)
            if ok and cut < len(content) and go(cut + 1, index + 1):
                return True
        return False

    return go(0, 0)


def strict_drop(doc):
    """The running lines for anchoring page documents; None for slides and sheets (loose check)."""
    if doc.page_kind not in ("page", None):
        return None
    return running_lines(sorted(doc.pages, key=lambda p: p.page_no))


def starts_in_order(chunks, stored: dict[int, str]) -> bool:
    """On a single-page document the parts start strictly later in the page, chunk after chunk."""
    last = -1
    for chunk in chunks:
        at = stored[chunk.page_start].find(chunk.content, last + 1)  # repeats: the next one
        if at < 0:
            return False
        last = at
    return True


TAIL = "1 A\nkort\n2 B\n" + body("p", 10) + "\n\n" + body("q", 22) + "\n\n\n" + body("r", 2)

RUNNING_ONLY_MIDDLE = [
    f"Kop\n{body('u', 8)}\nVoet 1",
    "Kop\n\nVoet 2",
    f"Kop\n{body('v', 8)}\nVoet 3",
]

BLANK_PAGES = [
    "1 Inleiding\n" + body("a", 6) + "\n\n\n" + body("b", 6) + "\n\n2 Eisen\nkort\n\n",
    "\n" + body("c", 20) + "\n\n" + body("d", 20) + "\n\n\n2.1 Planning\n" + body("e", 6),
]


def synthetic_docs() -> list[Doc]:
    sentence = "De inschrijver beschrijft de aanpak voor de migratie. "
    long_line = " ".join(f"Zin {n} over de opdracht en de eisen daarbij." for n in range(150))
    rows = [f"R{n} | Eis {n} | Voldoet aan de gestelde norm voor onderdeel {n}" for n in range(300)]
    return [
        make(BLANK_PAGES),
        make(RUNNING_ONLY_MIDDLE),
        make([f"Artikel {n} Begrip\n{body('t', 8)}\nVoet\n" for n in (1, 2, 3)]),
        make([f"A\n\nKop\n{body('m', 8)}\nPagina {n} van 3\n   " for n in (1, 2, 3)]),
        make([f"1 H\n{body('n', 5)}\n\n\nKop\nPagina {n} van 3\n  \n\n" for n in (1, 2, 3)]),
        make([f"\n  \nKop\n\n2 Eis\n{body('o', 8)}" for _ in range(3)]),
        make([TAIL]),
        make(
            [
                f"1 Inleiding\n{body('a', 30)}",
                f"2 Procedure\n{body('b', 30)}\n2.1 Planning\n{body('c')}",
            ]
        ),
        make(["\n".join(f"Regel {n} met tekst." for n in range(200))]),
        make(["\n\n".join([(sentence * 9).strip()] * 10) + "\n1 A\nx\n2 B\n" + long_line]),
        make(["\n\n\n".join(f"Regel {n} met tekst over de opdracht." for n in range(120))]),
        make(
            [
                f"A\nKoptekst\n{body('x')}\nVoet\nB",
                f"A\nKoptekst\n{body('y')}\nVoet",
                "A\nKoptekst\nVoet",
            ]
        ),
        make(["Kop 1\n\nkort\n\n", "Kop 2\n\nook kort", "T\n" + "x" * 300], page_kind="slide"),
        make(["Nr | Eis\n" + "\n".join(rows)], page_kind="sheet"),
        make(
            ["Nr | Eis\n\nR1 | " + "woord " * 700 + "\nR2 | kort\n\n\nR3 | " + "z" * 3000],
            page_kind="sheet",
        ),
        make(["Kolom " * 200 + "\nR1 | kort"], page_kind="sheet"),
    ]


def test_every_chunk_is_exact_page_text_split_at_page_joins():
    docs = synthetic_docs()
    snapshot = open_snapshot(SNAPSHOT)
    docs += list(load_tender(snapshot, 9001).docs.documents)
    assert any("\n\n" in p for d in docs[:1] for p in (x.text for x in d.pages))
    for doc in docs:
        stored = {p.page_no: p.text for p in doc.pages}
        chunks = chunk_document(doc)
        for chunk in chunks:
            ok = split_at_page_joins_ok(
                chunk, stored, sheet=doc.page_kind == "sheet", drop=strict_drop(doc)
            )
            assert ok, (doc.page_kind, chunk.chunk_index, chunk.content[:200])
        if len(stored) == 1 and doc.page_kind == "page":
            assert starts_in_order(chunks, stored), doc.page_kind


def test_a_chunk_spans_the_blank_edges_of_a_page_join():
    chunks = chunk_document(make(BLANK_PAGES))
    spanning = [c for c in chunks if c.page_start != c.page_end]
    assert spanning and any("\n\n\n" in c.content for c in spanning)
    stored = {1: BLANK_PAGES[0], 2: BLANK_PAGES[1]}
    assert all(split_at_page_joins_ok(c, stored, drop=set()) for c in spanning)
    # a copy with the page-edge blank lines dropped is rejected by the anchored check
    assert not split_at_page_joins_ok(
        replace(spanning[0], content=spanning[0].content.replace("\n\n\n", "\n", 1)),
        stored,
        drop=set(),
    )


def test_blank_lines_inside_a_chunk_are_kept():
    chunks = chunk_document(make(BLANK_PAGES))
    assert any("\n\n\n" in c.content for c in chunks)
    tail = [c for c in chunk_document(make([TAIL])) if c.section_path == "2 B"]
    assert len(tail) >= 2 and "\n\n\nr regel 0" in tail[-1].content


def test_no_chunk_exceeds_max_chars_on_any_path():
    snapshot = open_snapshot(SNAPSHOT)
    docs = synthetic_docs() + list(load_tender(snapshot, 9001).docs.documents)
    for doc in docs:
        for chunk in chunk_document(doc):
            assert 0 < len(chunk.content) <= MAX_CHARS, (doc.page_kind, len(chunk.content))


def test_long_sheet_rows_are_split_and_keep_the_header():
    rows = "Nr | Eis\n\nR1 | " + "woord " * 700 + "\nR2 | kort\n\n\nR3 | " + "z" * 3000
    chunks = chunk_document(make([rows], page_kind="sheet"))
    assert len(chunks) >= 4
    assert all(
        c.content.startswith("Nr | Eis\n") and len(c.content) <= TARGET_CHARS for c in chunks
    )
    assert sum(c.content.count("R2 | kort") for c in chunks) == 1


def test_notice_and_superseded_documents_are_not_chunked_but_qa_is():
    text = f"1 Inleiding\n{body('a', 8)}\n2 Eisen\n{body('b', 8)}"
    docs = Docs(
        (
            make([text], document_id=1),
            make([text], document_id=2, doc_type="notice"),
            make([text], document_id=3, is_current=False),
            make([text], document_id=4, is_current=False, doc_type="qa"),
            make([text], document_id=5, extraction_status="scanned"),
            make([""], document_id=6),
        )
    )
    assert {c.document_id for c in chunk_tender(docs)} == {1, 4}


def test_fixture_snapshot_tender_9001_is_chunked_and_9004_is_not():
    snapshot = open_snapshot(SNAPSHOT)
    docs_9001 = load_tender(snapshot, 9001).docs
    chunks = chunk_tender(docs_9001)
    assert {c.document_id for c in chunks} == {d.document_id for d in docs_9001.documents}
    assert chunk_tender(load_tender(snapshot, 9004).docs) == []
