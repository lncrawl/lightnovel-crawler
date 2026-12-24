"""Small helpers shared by source crawlers.

Kept deliberately small: anything only one source needs belongs in that source.
"""

from html import unescape
import re
from typing import (
    TYPE_CHECKING,
    Any,
    Callable,
    Iterable,
    Iterator,
    List,
    Optional,
    Pattern,
    Tuple,
    TypeVar,
    Union,
)

from bs4 import BeautifulSoup, Tag
from bs4.element import NavigableString

from ..exceptions import LNException

if TYPE_CHECKING:
    from scraper import PageSoup

    from ..core.crawler import Crawler

T = TypeVar("T")

#: Attributes lazy-loading scripts keep the real image URL in, before `src`.
IMAGE_ATTRS = ("data-lazy-src", "data-src", "data-original", "_src", "src")

#: Block-level tags that end a line in `html_to_lines`.
BLOCK_TAGS = r"p|h\d|li|div|figure|figcaption|ul|ol|tr|blockquote"


def image_url(crawler: "Crawler", tag: "PageSoup", page_url: Optional[str] = None) -> str:
    """Absolute URL of an `<img>`, lazy-load attributes first; "" when there is none.

    A `data:` placeholder is skipped, so the real URL in a later attribute wins.
    """
    if not tag:
        return ""
    for attr in IMAGE_ATTRS:
        value = str(tag.get(attr) or "").strip()
        if value and not value.startswith("data:"):
            return crawler.absolute_url(value, page_url)
    return ""


def require(value: Optional[T], what: str, url: Optional[str] = None) -> T:
    """Return *value*, or raise `LNException` naming what is missing (and where)."""
    if value is None or (isinstance(value, str) and not value):
        where = f" at {url}" if url else ""
        raise LNException(f"Missing {what}{where}")
    return value


def tag_text(tag: Any) -> str:
    """Visible text of a tag with whitespace collapsed to single spaces."""
    if not tag:
        return ""
    return " ".join(tag.get_text(" ", strip=True).split())


def html_to_lines(html: Optional[str], block_tags: str = BLOCK_TAGS) -> List[str]:
    """Non-empty text lines of an HTML fragment (`<br>` and block ends break lines)."""
    text = re.sub(r"<br\s*/?>", "\n", html or "", flags=re.IGNORECASE)
    text = re.sub(rf"</(?:{block_tags})>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", " ", text)
    lines: List[str] = []
    for raw in unescape(text).split("\n"):
        line = " ".join(raw.split())
        if line:
            lines.append(line)
    return lines


def pairwise(iterable: Iterable[T]) -> Iterator[Tuple[T, T]]:
    """`s -> (s0, s1), (s1, s2), ...` (`itertools.pairwise` needs Python 3.10)."""
    iterator = iter(iterable)
    previous = next(iterator, None)
    if previous is None:
        return
    for current in iterator:
        yield previous, current
        previous = current


# ----------------------------------------------------------------------------- #
# Post-processing of an extracted chapter body (an HTML string)
# ----------------------------------------------------------------------------- #


def _block_text(node: Union[Tag, NavigableString]) -> str:
    if isinstance(node, NavigableString):
        return " ".join(str(node).split())
    return " ".join(node.get_text(" ").split())


def drop_blocks(body: str, drop: Callable[[str, Tag], bool]) -> str:
    """Remove the top-level blocks of *body* for which `drop(text, tag)` is true.

    For notes a site puts in a paragraph of their own (credits, "read on our site",
    support links), which the cleaner's per-tag rules cannot reach without also
    matching the story text.
    """
    soup = BeautifulSoup(body or "", "html.parser")
    changed = False
    for tag in list(soup.find_all(recursive=False)):
        if drop(_block_text(tag), tag):
            tag.decompose()
            changed = True
    return str(soup) if changed else body


def drop_matching(
    body: str,
    pattern: Union[str, Pattern[str]],
    flags: int = 0,
    max_length: Optional[int] = None,
) -> str:
    """Remove the top-level blocks of *body* whose text matches *pattern*.

    *max_length* protects long paragraphs of story text that merely mention the phrase.
    """
    regex = re.compile(pattern, flags) if isinstance(pattern, str) else pattern

    def drop(text: str, tag: Tag) -> bool:
        if max_length is not None and len(text) > max_length:
            return False
        return bool(regex.search(text))

    return drop_blocks(body, drop)


def sub_text(
    body: str,
    pattern: Union[str, Pattern[str]],
    repl: Union[str, Callable[["re.Match[str]"], str]],
    flags: int = 0,
    drop_empty: bool = True,
) -> str:
    """Substitute *pattern* in the text nodes of *body*, leaving the markup alone.

    With *drop_empty*, a top-level block left without text or image is removed.
    """
    regex = re.compile(pattern, flags) if isinstance(pattern, str) else pattern
    soup = BeautifulSoup(body or "", "html.parser")
    touched = set()
    for node in list(soup.find_all(string=True)):
        if type(node) is not NavigableString:
            continue
        new = regex.sub(repl, str(node))
        if new != str(node):
            top = node
            while top.parent is not None and top.parent is not soup:
                top = top.parent
            touched.add(id(top))
            node.replace_with(new)
    if not touched:
        return body
    if drop_empty:
        for tag in list(soup.find_all(recursive=False)):
            if id(tag) in touched and not tag.get_text(strip=True) and not tag.find("img"):
                tag.decompose()
    return str(soup)
