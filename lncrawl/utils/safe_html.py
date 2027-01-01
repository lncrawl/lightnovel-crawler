"""Markup from a crawled site, cut down to what a chapter needs.

A chapter body and a synopsis are stored as HTML and shown inside the web app,
in e-books and in other readers. They come from a site nobody here controls, so
left as they are, a script or an event handler in them would run as the app, in
the browser of whoever reads the chapter.

Everything is written out again from an allow-list, never edited in place:

- a tag that formats text is kept, with the few attributes that mean something;
- a tag that runs, loads or posts something is dropped with what is inside it;
- any other tag is dropped and its text kept;
- a picture that WordPress put in place of an emoji is the emoji again;
- text is escaped, so a stray ``<`` cannot become a tag in a browser.

The page is read in one walk whose cost does not grow with how deeply it is
nested, since a small page of nested tags is the cheapest way to keep a worker
busy.
"""

from __future__ import annotations

from collections.abc import Iterator
from html import escape, unescape
import re

from bs4 import BeautifulSoup, Tag
from bs4.element import NavigableString, PageElement, PreformattedString

__all__ = ["book_html", "safe_html"]

#: Kept, with their text. A table keeps its shape and ruby its reading.
_KEPT_TAGS = frozenset(
    {"a", "abbr", "article", "aside", "b", "bdi", "bdo", "big", "blockquote", "br"}
    | {"canvas", "caption", "center", "cite", "code", "col", "colgroup", "dd", "del"}
    | {"details", "dfn", "div", "dl", "dt", "em", "figcaption", "figure", "h1", "h2"}
    | {"h3", "h4", "h5", "h6", "hr", "i", "img", "ins", "kbd", "li", "main", "mark"}
    | {"ol", "p", "pre", "q", "rp", "rt", "ruby", "s", "samp", "section", "small"}
    | {"span", "strike", "strong", "sub", "summary", "sup", "table", "tbody", "td"}
    | {"tfoot", "th", "thead", "time", "tr", "tt", "u", "ul", "var", "wbr"}
)
#: Dropped with everything inside: they run, load or post something, or a browser
#: reads what is inside them by other rules than this parser does.
_DROPPED_TAGS = frozenset(
    {"applet", "audio", "base", "button", "datalist", "dialog", "embed", "fieldset"}
    | {"form", "frame", "frameset", "head", "iframe", "input", "link", "math", "meta"}
    | {"noembed", "noframes", "noscript", "object", "option", "output", "plaintext"}
    | {"portal", "script", "select", "source", "style", "svg", "template", "textarea"}
    | {"title", "track", "video", "xmp"}
)
_VOID_TAGS = frozenset({"br", "col", "hr", "img", "wbr"})
_IMAGE_TAGS = frozenset({"canvas", "img"})
#: Kept when empty, or the cells after it would move to another column.
_CELL_TAGS = frozenset({"td", "th"})

_ANY_TAG_ATTRS = frozenset({"title", "lang", "dir"})
_TAG_ATTRS: dict[str, frozenset[str]] = {
    "a": frozenset({"href"}),
    "img": frozenset({"src", "alt", "width", "height"}),
    "canvas": frozenset({"width", "height"}),
    "td": frozenset({"colspan", "rowspan"}),
    "th": frozenset({"colspan", "rowspan", "scope"}),
    "col": frozenset({"span"}),
    "colgroup": frozenset({"span"}),
    "ol": frozenset({"start", "reversed", "type"}),
    "li": frozenset({"value"}),
    "time": frozenset({"datetime"}),
    "del": frozenset({"datetime"}),
    "ins": frozenset({"datetime"}),
    "details": frozenset({"open"}),
}
#: The only styling kept: it carries meaning in prose, and none of it can move an
#: element over the page or fetch anything.
_STYLE_PROPERTIES = frozenset({"font-style", "font-weight", "text-align", "text-decoration"})
_STYLE_VALUE = re.compile(r"[a-z0-9 \-]{1,40}", re.IGNORECASE)

# A browser drops these from an address before reading its scheme.
_IGNORED_IN_SCHEME = re.compile(r"[\x00-\x20]+")
_SCHEME = re.compile(r"([a-z][a-z0-9+.\-]*):", re.IGNORECASE)
_INLINE_IMAGE = re.compile(r"data:image/(png|jpe?g|gif|webp|avif|bmp);base64,", re.IGNORECASE)

#: The file is named after the code points of the character: `/emoji/11/svg/21a9.svg`.
_EMOJI = re.compile(
    r"(?:/emoji/|twemoji)[^?#]{0,60}/(?:svg|\d{2,3}x\d{2,3})/"
    r"([0-9a-f]{2,5}(?:-[0-9a-f]{2,5}){0,15})\.(?:svg|png)",
    re.IGNORECASE,
)


def _emoji(tag: Tag) -> str:
    """The character that *tag* is a picture of, or nothing."""
    found = _EMOJI.search(str(tag.get("src") or "")) if tag.name == "img" else None
    if found is None:
        return ""
    # Not `chr`, which makes a text of half a character that cannot be saved.
    return unescape("".join(f"&#x{code};" for code in found[1].split("-")))


def _safe_address(value: str, *, image: bool) -> bool:
    """Whether a browser would only ever fetch *value*, never run it."""
    compact = _IGNORED_IN_SCHEME.sub("", value)
    scheme = _SCHEME.match(compact)
    if scheme is None:
        return True  # relative: a path, a fragment, or ``//host/path``
    name = scheme.group(1).lower()
    if name in ("http", "https"):
        return True
    if image:
        return _INLINE_IMAGE.match(compact) is not None
    return name == "mailto"


# What a page of a book may point at: the web, itself, and the pictures packed with it.
_BOOK_LINK = re.compile(r"https?://|mailto:|#", re.IGNORECASE)
_BOOK_IMAGE = re.compile(r"https?://|images/[\w\-]+\.jpg\Z", re.IGNORECASE)


def _book_address(value: str, *, image: bool) -> bool:
    """Whether *value* leads to no file of the machine that converts the book."""
    if image:
        return bool(_BOOK_IMAGE.match(value) or _INLINE_IMAGE.match(value))
    return _BOOK_LINK.match(value) is not None


def _safe_style(value: str) -> str:
    kept = []
    for declaration in value.split(";"):
        name, _, setting = declaration.partition(":")
        name, setting = name.strip().lower(), setting.strip()
        if name in _STYLE_PROPERTIES and _STYLE_VALUE.fullmatch(setting):
            kept.append(f"{name}:{setting}")
    return ";".join(kept)


def _attributes(tag: Tag, in_book: bool) -> str:
    may_point_at = _book_address if in_book else _safe_address
    allowed = _TAG_ATTRS.get(tag.name, frozenset())
    parts = []
    for name, raw in tag.attrs.items():
        name = name.lower()
        value = " ".join(raw) if isinstance(raw, list) else str(raw if raw is not None else "")
        if name == "style":
            value = _safe_style(value)
            kept = bool(value)
        elif name in ("href", "src"):
            kept = name in allowed and may_point_at(value, image=name == "src")
        else:
            kept = name in allowed or name in _ANY_TAG_ATTRS
        if kept:
            parts.append(f' {name}="{escape(value, quote=True)}"')
    return "".join(parts)


def safe_html(html: str | None, *, images: bool = True) -> str:
    """*html* with only harmless markup left. Text is never lost, except what is
    inside a tag that is dropped whole, such as a script or a form.

    Without *images*, what held nothing but a picture goes too, so that no empty
    paragraph or link is left in its place. That is for a synopsis: only the
    pictures of a chapter are downloaded, and those of a synopsis are mostly adverts.
    """
    return _write_again(html, in_book=False, images=images)


def book_html(html: str | None, *, images: bool = True) -> str:
    """`safe_html` for a page of an e-book, without the relative addresses too.

    A browser looks those up on the site. Calibre takes them for files beside the book, and
    can be led out of it to pack a picture or a page of this machine into what it converts.
    """
    return _write_again(html, in_book=True, images=images)


def _write_again(html: str | None, *, in_book: bool, images: bool) -> str:
    if not html:
        return ""
    dropped = _DROPPED_TAGS if images else _DROPPED_TAGS | _IMAGE_TAGS
    soup = BeautifulSoup(html, "html.parser")
    parts: list[str] = []
    last_content = -1  # where in `parts` the last thing to see is
    # The children left to read of each open tag, its name if it is kept, and where it opened.
    stack: list[tuple[Iterator[PageElement], str, int]] = [(iter(soup.contents), "", 0)]
    while stack:
        children, name, opened = stack[-1]
        child = next(children, None)
        if child is None:
            stack.pop()
            if not name:
                continue
            if images or name in _CELL_TAGS or last_content > opened:
                parts.append(f"</{name}>")
            else:
                del parts[opened:]
        elif isinstance(child, PreformattedString):
            pass  # a comment, a doctype, a CDATA section
        elif isinstance(child, NavigableString):
            if child.strip():
                last_content = len(parts)
            parts.append(escape(str(child), quote=False))
        elif isinstance(child, Tag) and (emoji := _emoji(child)):
            last_content = len(parts)
            parts.append(escape(emoji, quote=False))
        elif not isinstance(child, Tag) or child.name in dropped:
            pass
        elif child.name not in _KEPT_TAGS:
            stack.append((iter(child.contents), "", 0))  # unwrapped: its text stays
        elif child.name in _VOID_TAGS:
            if child.name == "hr":
                last_content = len(parts)
            parts.append(f"<{child.name}{_attributes(child, in_book)}/>")
        else:
            stack.append((iter(child.contents), child.name, len(parts)))
            parts.append(f"<{child.name}{_attributes(child, in_book)}>")
    return "".join(parts)
