"""Plain-text escaping for strings that come from tenders, models or comments.

U1 needs a first version for the inbox; U3 extends this module (``safe_url`` and more tests).
``plain`` backslash-escapes every character Streamlit's Markdown could turn into a link, an
image, HTML, a colour directive or math, so the text always renders as text.
"""

from __future__ import annotations

from urllib.parse import urlsplit

_SPECIAL = frozenset("\\`*_{}[]()<>#+-.!|~$:&@^=\"'%")


def plain(value: object) -> str:
    """Return ``value`` as text that Markdown renders literally (control characters dropped)."""
    text = "" if value is None else str(value)
    cleaned = "".join(ch if ch in "\n\t" or ch.isprintable() else " " for ch in text)
    return "".join("\\" + ch if ch in _SPECIAL else ch for ch in cleaned).replace("\n", "  \n")


def safe_url(url: str | None) -> str | None:
    """Return ``url`` only when it is a plain https link: a host, no credentials, no whitespace."""
    if not url or any(ch.isspace() or not ch.isprintable() for ch in url):
        return None
    try:
        parts = urlsplit(url)
        host = parts.hostname
        parts.port  # noqa: B018 - raises ValueError on a bad port
    except ValueError:
        return None
    if parts.scheme != "https" or not host or parts.username or parts.password:
        return None
    return url
