"""WhiteMoon Light Translations (whitemoonlighttranslations.com).

WordPress (bitacora theme) on the WP REST API: one category per novel, one post
per chapter, body from ``content.rendered``. The "Uncategorized" category holds
loose posts, not a novel, so it is excluded.

The novel page is a WP page whose title matches the category name. It shows the
original title, the original author (not the WP uploader), chapter counts, tags
and a summary. It shows neither a status nor a cover image, so ``status`` stays
unknown and ``novel_cover`` stays empty.

Human translation by the site's own team (translator credits and T/N notes in
the bodies); no MTL marker was found. Chapter bodies lose the ko-fi supporter
blocks, the previous/TOC/next nav and the ko-fi advance-chapter list.
"""

from difflib import SequenceMatcher
from html import unescape
import logging
import re
from typing import Any, Dict, List, Optional

from lncrawl.core import Novel, PageSoup
from lncrawl.templates.wpcategory import WpCategoryTemplate

logger = logging.getLogger(__name__)

_LABEL_RE = re.compile(
    r"^(Original title|Original author|Original publisher|Author|Title|Total chapters|"
    r"Chapters|Translation|Status|Tags|Summary|Novel synopsis|Synopsis|Share this|Like this)"
    r"\s*(?::|$)\s*(.*)$",
    re.IGNORECASE,
)
_MULTI = {"tags", "summary", "novel synopsis", "synopsis"}
#: site tag prepended to some chapter titles, e.g. "[ILivestreamDivination] Chapter 47.3 ..."
_TITLE_TAG = re.compile(r"^\s*\[ILivestreamDivination\]\s*")
_JUNK_LINE = re.compile(
    r"(?i)ko-?fi|buy me a coffee|^\s*(table of contents|toc|(previous|next) chapter)\s*$"
)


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
                re.search(r"\(\d+\)$", line) or re.match(r"^(Extra|Chapters?)\s", line)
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


class WhiteMoonLightTranslations(WpCategoryTemplate):
    base_url = ["https://whitemoonlighttranslations.com/"]
    excluded_categories = {"uncategorized"}

    category_search = True
    skip_locked_posts = True
    body_from_rest = True

    def initialize(self) -> None:
        super().initialize()
        self.cleaner.bad_text_regex.update(
            {
                r"(?i:ko-?fi)",  # supporter begging and ko-fi advance-chapter links
                r"^\s*(Previous|Next) Chapter\s*$",
                r"^\s*Table of Contents\s*$",
                r"translated by",  # per-chapter credit line
                r"^\s*Chapter [\d.]+\s*[—–-]",  # advance-chapter list entries
                r"^\s*Chapter [\d.]+\s*$",
                r"^\s*[—–]\s*\S",  # the title half of those entries
            }
        )

    def read_novel(self, novel: Novel) -> None:
        super().read_novel(novel)
        for chapter in novel.chapters:
            title = _TITLE_TAG.sub("", chapter.title or "").strip()
            if title:
                chapter.title = title

    def _novel_page(self, name: str) -> Optional[str]:
        data = self._api("pages?per_page=100&_fields=link,title")
        for p in data if isinstance(data, list) else []:
            if _same_title(name, unescape(p.get("title", {}).get("rendered", ""))):
                return str(p.get("link") or "") or None
        return None

    def parse_novel_extras(self, cat: Dict[str, Any], soup: PageSoup, novel: Novel) -> None:
        url = self._novel_page(cat["name"])
        if not url:
            logger.warning("No novel page found for %s", cat["name"])
            return
        page = self.scraper.get_soup(url)
        el = page.select_one("div.entry-content")
        if not el:
            logger.warning("No metadata block on %s", url)
            return
        sec = _sections(el.get_text("\n", strip=True).split("\n"))

        author = sec.get("author", "")
        if author:
            novel.author = author
        novel.original_publisher = sec.get("original publisher", "") or ""
        tags = re.sub(r"\s*(First )?Novel Updates? page\s*$", "", sec.get("tags", ""))
        novel.tags = [t.strip() for t in tags.split(",") if t.strip()]
        summary = sec.get("summary", "").strip()
        if summary:
            novel.synopsis = summary
        if novel.tags or summary:
            logger.info("Metadata read from %s", url)
