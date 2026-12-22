"""Zia Reads (ziareads.com).

WordPress on the WP REST API: one category per novel, one post per chapter,
body from ``content.rendered``. The "Completed" and "Ongoing" categories are
status buckets, not novels, so they are excluded.

Some categories are named by an abbreviation after the title, e.g. "The Meow
Meow Inn (MEOW)". The suffix is stripped; the stripped name is the title. The novel pages are dated posts listed on /projects/, which is
how they are found (title match). The page shows original title, author,
chapter count, status (the Status line, not the chapter count), tags and a
synopsis. The synopsis is cut before the site's chapter list.

Adult content: the site marks no R18 / adult flag; its BL tag is a genre
label, so ``is_adult`` is not set. Human translation: credits in the bodies;
no MTL marker was found.
"""

from difflib import SequenceMatcher
from html import unescape
import logging
import re
from typing import Any, Dict, List, Optional, Tuple

from lncrawl.core import Novel, PageSoup, SearchResult
from lncrawl.core.models import NovelStatus
from lncrawl.templates.wpcategory import WpCategoryTemplate

logger = logging.getLogger(__name__)

_ABBR_RE = re.compile(r"\s*\([A-Z0-9][A-Z0-9 ]{0,7}\)\s*$")
_LABEL_RE = re.compile(
    r"^(Original title|Original author|Original publisher|Author|Title|Total chapters|"
    r"Chapters|Translation|Status|Tags|Summary|Novel synopsis|Synopsis|Share this|Like this)"
    r"\s*(?::|$)\s*(.*)$",
    re.IGNORECASE,
)
_MULTI = {"tags", "summary", "novel synopsis", "synopsis"}
_JUNK_LINE = re.compile(
    r"(?i)ko-?fi|buy me a coffee|^\s*(table of contents|toc|(previous|next) chapter)\s*$"
)


def _strip_abbr(title: str) -> str:
    return _ABBR_RE.sub("", unescape(title)).strip()


def _sections(lines: List[str]) -> Dict[str, str]:
    """Label -> value. Single-line fields take one line; tags and synopsis run on."""
    out: Dict[str, List[str]] = {}
    cur: Optional[str] = None
    pending = False
    for raw in lines:
        line = raw.strip()
        if not line:
            continue
        if cur in _MULTI and _JUNK_LINE.search(line):
            continue
        m = _LABEL_RE.match(line)
        if m:
            key = (m.group(1) or "").lower()
            cur = key
            out.setdefault(key, [])
            pending = False
            if (m.group(2) or "").strip():
                out[key].append((m.group(2) or "").strip())
            elif key not in _MULTI:
                pending = True
            continue
        if cur is None:
            continue
        if cur in _MULTI:
            if cur in ("summary", "synopsis", "novel synopsis") and (
                re.search(r"\(\d+\)$", line) or re.match(r"^(Extra|Chapter)\s", line)
            ):
                cur = None  # chapter list after the blurb
                continue
            out[cur].append(line)
        elif pending:
            out[cur].append(line)
            pending = False
    return {k: " ".join(v) if k == "tags" else "\n".join(v) for k, v in out.items()}


def _key(s: str) -> str:
    s = unescape(s).replace("’", "'").replace("‘", "'").lower()
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def _same_title(a: str, b: str) -> bool:
    a, b = _key(a), _key(b)
    if not a or not b:
        return False
    if a == b:
        return True
    short, long_ = sorted((a, b), key=len)
    if len(short) >= 12 and long_.startswith(short):
        return True
    return SequenceMatcher(None, a, b).ratio() >= 0.85


class ZiaReads(WpCategoryTemplate):
    base_url = ["https://ziareads.com/"]
    language = "en"
    excluded_categories = {"completed", "ongoing"}

    category_search = True
    skip_locked_posts = True
    body_from_rest = True

    def initialize(self) -> None:
        super().initialize()
        self.cleaner.bad_css.update({"img[src*='ko-fi-button']"})
        self.cleaner.bad_text_regex.update(
            {
                r"(?i:ko-?fi)",
                r"^\s*TOC\s*$",
                r"^\s*Note\s*$",
                r"^\s*(Previous|Next) Chapter\s*$",
                r"^\s*Table of Contents\s*$",
            }
        )

    def _cat_result(self, c: Dict[str, Any]) -> SearchResult:
        res = super()._cat_result(c)
        res.title = _strip_abbr(res.title)
        return res

    def _novel_page(self, name: str) -> Optional[Tuple[str, str]]:
        """(url, title) of the dated novel post listed on /projects/."""
        page = self.scraper.get_soup(f"{self.home_url}projects/")
        for a in page.select("a[href]"):
            href = str(a.get("href") or "")
            title = a.text.strip()
            if (
                not re.search(r"ziareads\.com/\d{4}/\d{2}/\d{2}/", href)
                or not title
                or title == "More…"
            ):
                continue
            if _same_title(name, title):
                return href, title
        return None

    def parse_novel_extras(self, cat: Dict[str, Any], soup: PageSoup, novel: Novel) -> None:
        novel.title = _strip_abbr(novel.title)
        found = self._novel_page(novel.title)
        if not found:
            logger.warning("No novel page found for %s", cat["name"])
            return
        url, _ = found
        page = self.scraper.get_soup(url)
        el = page.select_one("div.entry-content")
        if not el:
            logger.warning("No metadata block on %s", url)
            return
        sec = _sections(el.get_text("\n", strip=True).split("\n"))

        cover = next(
            (
                str(i.get("src") or "")
                for i in el.select("img")
                if "cover" in str(i.get("src") or "").lower()
            ),
            "",
        )
        if cover:
            novel.cover_url = cover

        author = sec.get("author", "")
        if author:
            novel.author = author
        novel.original_publisher = sec.get("original publisher", "") or ""
        tags = sec.get("tags", "")
        novel.tags = [t.strip() for t in tags.split(",") if t.strip()]
        synopsis = sec.get("synopsis", "").strip()
        if synopsis:
            novel.synopsis = synopsis

        status = sec.get("status", "").lower()
        if status.startswith("ongoing"):
            novel.status = NovelStatus.ongoing.value
        elif status.startswith("completed"):
            novel.status = NovelStatus.completed.value
        elif status.startswith("hiatus"):
            novel.status = NovelStatus.hiatus.value
