"""safe_text: plain and safe_url (plan U3)."""

from __future__ import annotations

import pytest

from app.safe_text import plain, safe_url

HOSTILE = [
    "![x](https://evil.example/a.png)",
    "[click](javascript:alert(1))",
    "<img src=x onerror=alert(1)>",
    "<script>alert(1)</script>",
    "[a]: https://evil.example",
    ":red[x]",
    r"$\href{https://evil.example}{x}$",
]


@pytest.mark.parametrize("text", HOSTILE)
def test_plain_escapes_every_markdown_trigger(text: str) -> None:
    out = plain(text)
    for i, ch in enumerate(out):
        if ch in "[]()<>!$:":
            assert out[i - 1] == "\\"


def test_plain_keeps_newlines_as_breaks_and_handles_none() -> None:
    assert plain("a\nb") == "a  \nb"
    assert plain(None) == ""


@pytest.mark.parametrize(
    "url",
    [
        "javascript:alert(1)",
        "http://example.com/a",
        "https://user:pw@example.com/",
        "https://user@example.com/",
        "https://exa mple.com/",
        "https://example.com/a b",
        "https:///path",
        "https://example.com:99999/",
        "//example.com",
        "",
        None,
        "https://example.com/\n",
    ],
)
def test_safe_url_rejects(url: str | None) -> None:
    assert safe_url(url) is None


def test_safe_url_accepts_plain_https() -> None:
    assert safe_url("https://www.tenderned.nl/a?b=1") == "https://www.tenderned.nl/a?b=1"
