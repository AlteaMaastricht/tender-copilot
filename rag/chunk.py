"""Chunking of stored page text into passages for retrieval (search plan S1).

No model is needed: boundaries are counted in characters. A chunk is made of whole lines of one
page, or of consecutive pages joined with a newline, so a quote inside one page's part of a chunk
is a substring of that page's stored text. A quote that spans a page join fails the citation
check, by design.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal, NamedTuple

from pipeline.citations import PageText
from pipeline.inputs import DocsView, DocView, is_readable

TARGET_CHARS = 1_500
MAX_CHARS = 2_000
MIN_CHARS = 200
FIXED_OVERLAP_CHARS = 200
EDGE_LINES = 2  # lines at the top and bottom of a page checked for running headers
REPEAT_SHARE = 0.5
LONG_LINE_CHARS = 400  # a longer line is cut into sentences so that it can be packed and overlapped
MAX_HEADING_CHARS = 120
MAX_HEADING_WORDS_WITH_STOP = 8
SHEET_HEADER_CHARS = 400  # a longer header line is repeated as its first 400 characters

ChunkMethod = Literal["heading", "fixed"]

# A clause number, then text. The depth is the number of parts.
_NUMBERED = re.compile(r"^(\d{1,2}(?:\.\d{1,2}){0,3})\.?\s+[^\W\d_]")
_KEYWORD = re.compile(r"^(hoofdstuk|chapter|paragraaf|bijlage|annex|artikel|article)\s+\S", re.I)
HEADING = re.compile(
    r"^(?:\d{1,2}(?:\.\d{1,2}){0,3}\.?\s+[^\W\d_]"
    r"|(?:hoofdstuk|chapter|paragraaf|bijlage|annex|artikel|article)\s+\S)",
    re.I,
)
_PAGE_NUMBER = re.compile(r"^\d{1,4}\s*(?:/|van|of|uit)\s*\d{1,4}$", re.I)
_DEPTH_TWO = {"artikel", "article"}
_DIGITS = re.compile(r"\d+")
_SENTENCE_END = re.compile(r"(?<=[.!?])(\s+)(?=[A-ZÀ-ÖØ-Þ])")
_SPACE = re.compile(r"\s+")


@dataclass(frozen=True, slots=True)
class ChunkDraft:
    document_id: int
    chunk_index: int
    section_path: str  # "4 Selectie > 4.2 Geschiktheidseisen", "" when none
    page_start: int
    page_end: int
    language: str | None
    content: str
    chunk_method: ChunkMethod


class _Unit(NamedTuple):
    """A piece of a line: its text and the separator that followed it in the stored text."""

    page: int
    text: str
    sep: str  # "\n" after a line, the consumed white space after a sentence cut from a long line
    line_start: bool  # False for the second and later pieces of a split line


class _Section(NamedTuple):
    parent: tuple[str, ...]
    path: str
    units: list[_Unit]


# --- readability ---------------------------------------------------------------------------------


def _is_searchable(doc: DocView) -> bool:
    """Readable (pipeline P0) and either current or a Q&A version."""
    return is_readable(doc) and (doc.is_current or doc.doc_type == "qa")


# --- running headers and footers -----------------------------------------------------------------


def _normal(line: str) -> str:
    return _DIGITS.sub("#", line.strip()).casefold()


def _edge_indexes(lines: Sequence[str]) -> set[int]:
    filled = [i for i, line in enumerate(lines) if line.strip()]
    return set(filled[:EDGE_LINES]) | set(filled[-EDGE_LINES:])


def _is_heading(line: str) -> bool:
    return bool(headings([line]))


def running_lines(pages: Sequence[PageText]) -> set[str]:
    """Normalised edge lines that occur on at least REPEAT_SHARE of the pages (digits as `#`)."""
    if len(pages) < 2:
        return set()
    counts: dict[str, int] = {}
    for page in pages:
        lines = page.text.split("\n")
        edge = [lines[i] for i in _edge_indexes(lines) if not _is_heading(lines[i])]
        for key in {_normal(line) for line in edge}:
            counts[key] = counts.get(key, 0) + 1
    needed = max(2, REPEAT_SHARE * len(pages))
    return {key for key, count in counts.items() if count >= needed}


# --- headings ------------------------------------------------------------------------------------


def headings(lines: Sequence[str]) -> list[tuple[int, str, int]]:
    """Heading lines as `(line index, text, depth)`."""
    found: list[tuple[int, str, int]] = []
    for index, raw in enumerate(lines):
        text = raw.strip()
        if not text or len(text) > MAX_HEADING_CHARS:
            continue
        if not HEADING.match(text) or _PAGE_NUMBER.match(text):
            continue
        if text.endswith(".") and len(text.split()) > MAX_HEADING_WORDS_WITH_STOP:
            continue  # a numbered sentence, not a heading
        numbered = _NUMBERED.match(text)
        if numbered:
            found.append((index, text, numbered.group(1).count(".") + 1))
            continue
        keyword = _KEYWORD.match(text)
        if keyword:
            found.append((index, text, 2 if keyword.group(1).casefold() in _DEPTH_TWO else 1))
    return found


# --- units ---------------------------------------------------------------------------------------


def _split_long(text: str, limit: int = TARGET_CHARS) -> list[tuple[str, str]]:
    """Cut a long line into `(piece, following white space)` at sentence ends, then white space."""
    pieces: list[tuple[str, str]] = []
    start = 0
    for match in _SENTENCE_END.finditer(text):
        pieces.append((text[start : match.start()], match.group(1)))
        start = match.end()
    pieces.append((text[start:], ""))
    out: list[tuple[str, str]] = []
    for piece, sep in pieces:
        while len(piece) > limit:
            cut = piece.rfind(" ", 0, limit)
            if cut <= 0:
                out.append((piece[:limit], ""))  # no white space at all: cut hard
                piece = piece[limit:]
                continue
            gap = _SPACE.match(piece, cut)
            end = gap.end() if gap else cut + 1
            out.append((piece[:cut], piece[cut:end]))
            piece = piece[end:]
        out.append((piece, sep))
    return out


def _dropped(lines: Sequence[str], drop: set[str]) -> set[int]:
    """Running lines at the very top or bottom of a page, so the rest stays one contiguous piece."""
    if not drop:
        return set()
    filled = [i for i, line in enumerate(lines) if line.strip()]
    gone: set[int] = set()
    top = [i for i in _run(lines, filled[:EDGE_LINES], drop)]
    bottom = [i for i in _run(lines, filled[::-1][:EDGE_LINES], drop)]
    if top:
        gone.update(range(0, max(top) + 1))  # including blank lines up to the page edge
    if bottom:
        gone.update(range(min(bottom), len(lines)))
    return gone


def _run(lines: Sequence[str], order: Sequence[int], drop: set[str]) -> list[int]:
    found: list[int] = []
    for i in order:
        if _normal(lines[i]) not in drop or _is_heading(lines[i]):
            break
        found.append(i)
    return found


def _units(pages: Sequence[PageText], drop: set[str]) -> list[_Unit]:
    units: list[_Unit] = []
    for page in pages:
        lines = page.text.split("\n")
        gone = _dropped(lines, drop)
        if len(gone) == len(lines):
            units.append(_Unit(page.page_no, "", "\n", True))  # keeps the page in the page range
        for index, line in enumerate(lines):
            if index in gone:
                continue
            if len(line) <= LONG_LINE_CHARS:
                units.append(_Unit(page.page_no, line, "\n", True))
                continue
            pieces = _split_long(line)
            for n, (piece, sep) in enumerate(pieces):
                last = n == len(pieces) - 1
                units.append(_Unit(page.page_no, piece, "\n" if last else sep, n == 0))
    return units


def _blank(unit: _Unit) -> bool:
    return not unit.text.strip()


def _trim(units: Sequence[_Unit]) -> list[_Unit]:
    start, end = 0, len(units)
    while start < end and _blank(units[start]):
        start += 1
    while end > start and _blank(units[end - 1]):
        end -= 1
    return list(units[start:end])


def _text(units: Sequence[_Unit]) -> str:
    """The stored text of the units; the last separator is not part of the content."""
    return "".join(u.text + u.sep for u in units[:-1]) + units[-1].text if units else ""


def _size(units: Sequence[_Unit]) -> int:
    return len(_text(units))


def _draft(
    doc: DocView, path: str, units: Sequence[_Unit], method: ChunkMethod, index: int
) -> ChunkDraft:
    return ChunkDraft(
        document_id=doc.document_id,
        chunk_index=index,
        section_path=path,
        page_start=units[0].page,
        page_end=units[-1].page,
        language=doc.language,
        content=_text(units),
        chunk_method=method,
    )


# --- splitting and merging -----------------------------------------------------------------------


def _pieces(units: Sequence[_Unit]) -> list[list[_Unit]]:
    """Split an over-long run near TARGET_CHARS: at blank lines first, then at line ends.

    Pieces are consecutive and untrimmed until the end, so a merge never drops a blank line, and the
    run left after a cut is cut again until it fits, so no piece carries text past the limit.
    """
    pieces: list[list[_Unit]] = []
    current: list[_Unit] = []
    for unit in units:
        current.append(unit)
        while len(current) > 1 and _size(_trim(current)) > TARGET_CHARS:
            cut = _last_blank(current[:-1]) or len(current) - 1
            pieces.append(current[:cut])
            current = current[cut:]
    if current:
        pieces.append(current)
    if len(pieces) > 1 and _size(_trim(pieces[-1])) < MIN_CHARS:
        merged = [*pieces[-2], *pieces[-1]]
        if _size(_trim(merged)) <= MAX_CHARS:
            pieces[-2:] = [merged]
    return [t for t in (_trim(p) for p in pieces) if t]


def _last_blank(units: Sequence[_Unit]) -> int:
    """Index just after the last blank line that leaves at least MIN_CHARS before it, or 0."""
    for i in range(len(units) - 1, 0, -1):
        if _blank(units[i]) and _size(_trim(units[:i])) >= MIN_CHARS:
            return i + 1
    return 0


def _merge_small(sections: list[_Section]) -> list[_Section]:
    merged: list[_Section] = []
    i = 0
    while i < len(sections):
        current = sections[i]
        i += 1
        while (
            i < len(sections)
            and _size(_trim(current.units)) < MIN_CHARS
            and sections[i].parent == current.parent
            and _size(_trim([*current.units, *sections[i].units])) <= TARGET_CHARS
        ):
            current = _Section(current.parent, current.path, [*current.units, *sections[i].units])
            i += 1
        merged.append(current)
    return merged


def _sections(units: list[_Unit], found: list[tuple[int, str, int]]) -> list[_Section]:
    sections: list[_Section] = []
    stack: list[tuple[int, str]] = []
    starts = [(0, None, 0), *[(i, text, depth) for i, text, depth in found]]
    if found and found[0][0] == 0:
        starts = starts[1:]
    for n, (start, text, depth) in enumerate(starts):
        end = starts[n + 1][0] if n + 1 < len(starts) else len(units)
        if text is not None:
            while stack and stack[-1][0] >= depth:
                stack.pop()
            stack.append((depth, text))
        body = units[start:end]
        if any(not _blank(u) for u in body):
            texts = tuple(t for _, t in stack)
            sections.append(_Section(texts[:-1], " > ".join(texts), body))
    return sections


def _heading_chunks(doc: DocView, units: list[_Unit], found: list[tuple[int, str, int]]):
    out: list[ChunkDraft] = []
    for section in _merge_small(_sections(units, found)):
        body = _trim(section.units)
        if not body:
            continue
        parts = [body] if _size(body) <= MAX_CHARS else _pieces(body)
        for part in parts:
            out.append(_draft(doc, section.path, part, "heading", len(out)))
    return out


# --- fixed windows -------------------------------------------------------------------------------


def _windows(units: Sequence[_Unit]) -> list[list[_Unit]]:
    windows: list[list[_Unit]] = []
    start = 0
    while start < len(units):
        end = start + 1
        while end < len(units) and _size(units[start : end + 1]) <= TARGET_CHARS:
            end += 1
        windows.append(list(units[start:end]))
        if end >= len(units):
            break
        back, taken = end, 0
        while back > start + 1 and taken + len(units[back - 1].text + units[back - 1].sep) <= (
            FIXED_OVERLAP_CHARS
        ):
            back -= 1
            taken += len(units[back].text + units[back].sep)
        start = max(back, start + 1)
    return windows


def _fixed_chunks(doc: DocView, units: list[_Unit]) -> list[ChunkDraft]:
    out: list[ChunkDraft] = []
    for window in _windows(units):
        body = _trim(window)
        if body:
            out.append(_draft(doc, "", body, "fixed", len(out)))
    return out


# --- slides and sheets ---------------------------------------------------------------------------


def _slide_chunks(doc: DocView) -> list[ChunkDraft]:
    slides: list[tuple[str, list[_Unit]]] = []
    for page in doc.pages:
        body = _trim(_units([page], set()))
        if body:
            first = next(u.text.strip() for u in body if not _blank(u))
            slides.append((first, body))
    out: list[ChunkDraft] = []
    i = 0
    while i < len(slides):
        path, body = slides[i]
        i += 1
        while (
            i < len(slides)
            and _size(body) < MIN_CHARS
            and _size(slides[i][1]) < MIN_CHARS
            and _size([*body, *slides[i][1]]) <= TARGET_CHARS
        ):
            body = [*body, *slides[i][1]]
            i += 1
        for part in [body] if _size(body) <= MAX_CHARS else _pieces(body):
            out.append(_draft(doc, path, part, "heading", len(out)))
    return out


def _header_cut(line: str) -> tuple[str, str]:
    """The repeated header (cut at white space, never mid-word) and the rest of a wide line."""
    if len(line) <= SHEET_HEADER_CHARS:
        return line, ""
    cut = line.rfind(" ", 0, SHEET_HEADER_CHARS + 1)
    if cut <= 0:
        return line[:SHEET_HEADER_CHARS], line[SHEET_HEADER_CHARS:]
    return line[:cut], line[cut + 1 :]


def _sheet_chunks(doc: DocView) -> list[ChunkDraft]:
    out: list[ChunkDraft] = []
    for page in doc.pages:
        lines = page.text.split("\n")
        first = next((i for i, line in enumerate(lines) if line.strip()), None)
        if first is None:
            continue
        header, rest = _header_cut(lines[first])  # the rest of a very wide header line
        budget = max(TARGET_CHARS - len(header) - 1, MIN_CHARS)
        rows: list[_Unit] = []
        for line in [rest, *lines[first + 1 :]] if rest else lines[first + 1 :]:
            pieces = _split_long(line, budget) if len(line) > budget else [(line, "\n")]
            for n, (piece, sep) in enumerate(pieces):
                last = n == len(pieces) - 1
                rows.append(_Unit(page.page_no, piece, "\n" if last else sep, n == 0))
        blocks: list[list[_Unit]] = []
        block: list[_Unit] = []
        for unit in rows:
            if block and len(header) + 1 + _size(_trim([*block, unit])) > TARGET_CHARS:
                blocks.append(block)
                block = []
            block.append(unit)
        blocks.append(block)
        trimmed = [t for t in (_trim(b) for b in blocks) if t] or [[]]
        for rows_in_block in trimmed:
            content = header + ("\n" + _text(rows_in_block) if rows_in_block else "")
            out.append(
                ChunkDraft(
                    document_id=doc.document_id,
                    chunk_index=len(out),
                    section_path=f"sheet {page.page_no}",
                    page_start=page.page_no,
                    page_end=page.page_no,
                    language=doc.language,
                    content=content,
                    chunk_method="fixed",
                )
            )
    return out


# --- entry points --------------------------------------------------------------------------------


def chunk_document(doc: DocView) -> list[ChunkDraft]:
    """Chunks of one document in reading order; `chunk_index` runs 0, 1, ... per document."""
    if doc.page_kind == "slide":
        return _slide_chunks(doc)
    if doc.page_kind == "sheet":
        return _sheet_chunks(doc)
    pages = sorted(doc.pages, key=lambda p: p.page_no)
    units = _units(pages, running_lines(pages))
    whole = [
        u.text if u.line_start and (i + 1 == len(units) or units[i + 1].line_start) else ""
        for i, u in enumerate(units)
    ]
    found = headings(whole)
    if len(found) < 2:
        return _fixed_chunks(doc, units)
    return _heading_chunks(doc, units, found)


def chunk_tender(docs: DocsView) -> list[ChunkDraft]:
    """Chunks of every searchable document: readable, and current or a Q&A version."""
    return [c for doc in docs.documents if _is_searchable(doc) for c in chunk_document(doc)]
