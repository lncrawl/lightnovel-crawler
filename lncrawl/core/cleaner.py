"""Turns the text of a chapter into plain paragraphs, for a site that nothing is known about.

A definition says itself what to take out of a page, so only `GenericCrawler` needs this. It is about
what is not part of the story. What is safe to show is decided by `safe_html`, which runs later.
"""

import re
import unicodedata

from bs4 import Comment, Tag
from scraper import PageSoup

__all__ = ["extract_contents"]

# What stands between two paragraphs while the text is put together
_BREAK = "<br>"

_LINE_BREAK = re.compile(r"\s*[\t\n\v\f\r\x85\u2028\u2029]\s*")
_LESS_THAN = re.compile(r"<|\\u003c", re.IGNORECASE)
_MORE_THAN = re.compile(r">|\\u003e", re.IGNORECASE)

_NOT_STORY = ",".join(
    [
        "address",
        "amp-auto-ads",
        "audio",
        "button",
        "figcaption",
        "footer",
        "form",
        "header",
        "iframe",
        "input",
        "ins",
        "map",
        "nav",
        "noscript",
        "object",
        "output",
        "pirate",
        "script",
        "select",
        "source",
        "style",
        "template",
        "textarea",
        "tfoot",
        "video",
        ".adblock-service",
        ".sharedaddy",
        ".saboxplugin-wrap",
        ".adbox",
        ".ads-middle",
        ".ads",
        ".adsbygoogle",
        ".adsense-code",
        ".cb_p6_patreon_button",
        ".code-block",
        ".ezoic-ad-adaptive",
        ".ezoic-ad",
        ".ezoic-adpicker-ad",
        ".googlepublisherads",
        ".inline-ad-slot",
        ".jp-relatedposts",
        ".wp-post-navigation",
        "a[href*='patreon.com']",
        "a[href*='paypal.me']",
    ]
)

# Each of these is a paragraph of its own
_BLOCKS = frozenset(
    {"article", "aside", "div", "h1", "h2", "h3", "h4", "h5", "h6", "main", "p", "section"}
)
# Of these only the text is kept
_PLAIN = frozenset({"a", "abbr", "acronym", "label", "span", "time"})
_KEPT_WHOLE = frozenset({"canvas", "img", "pre"})

# Where the address of a picture is, first the ones of a picture that a script loads later
_IMAGE_SOURCES = ("data-lazy-src", "data-src", "src")


def extract_contents(soup: PageSoup) -> str:
    """The paragraphs and pictures in *soup*, which this changes."""
    root = soup.tag
    if not isinstance(root, Tag):
        return ""
    for tag in root.select(_NOT_STORY):
        tag.extract()
    for image in root.find_all("img"):
        source = next(filter(None, map(image.get, _IMAGE_SOURCES)), None)
        if source:
            image.attrs = {"src": source}
        else:
            image.extract()
    paragraphs = " ".join(_pieces(root)).split(_BREAK)
    return "".join(f"<p>{p.strip()}</p>" for p in paragraphs if p.strip())


def _pieces(tag: Tag) -> list[str]:
    pieces: list[str] = []
    for child in tag.contents:
        if isinstance(child, Comment):
            continue
        if not isinstance(child, Tag):
            pieces.append(_clean_text(str(child)))
            continue
        if child.name in _KEPT_WHOLE:
            pieces.append(str(child))
            continue
        if child.name in ("br", "hr"):
            pieces.append(_BREAK)
            continue

        is_block = child.name in _BLOCKS
        if is_block:
            pieces.append(_BREAK)
        for line in " ".join(_pieces(child)).split(_BREAK):
            line = line.strip()
            if not line:
                continue
            if not is_block and child.name not in _PLAIN:
                line = f"<{child.name}>{line}</{child.name}>"
            pieces += [line, _BREAK]
        if not is_block and pieces and pieces[-1] == _BREAK:
            pieces.pop()

    return [piece.strip() for piece in pieces if piece.strip()]


def _clean_text(text: str) -> str:
    # A line break in the source of a page is only a space, and dropping it joins two words.
    text = _LINE_BREAK.sub(" ", text).strip()
    text = "".join(c for c in text if unicodedata.category(c) not in ("Cc", "Cf"))
    return _MORE_THAN.sub("&gt;", _LESS_THAN.sub("&lt;", text))
