"""PurplyLy Translations (purplelytranslations.com).

WordPress on the WP REST API: one category per novel, one post per chapter,
body from ``content.rendered``. Pseudo-categories excluded: "Updates" (the
site's feed of new chapters), "Art" and "BL misc" (one stray post, no novel).

The novel page is a WP page whose title matches the category name. It shows
the original title, original author, original publisher, chapter count and
translation status, then the synopsis. Its og:image is the only image on the
page and is a banner (1200x519), so no cover is taken from it.

Human translation by PurplyLy (author notes "PurpleLy has something to say"
are kept); no MTL marker was found. Chapter bodies lose the ad blocks and the
list of the site's other novels at the end of each chapter.
"""

from difflib import SequenceMatcher
from html import unescape
import logging
import re
from typing import Any, Dict, List, Optional, Set

from lncrawl.core import Novel, PageSoup
from lncrawl.core.models import NovelStatus
from lncrawl.templates.wpcategory import WpCategoryTemplate

logger = logging.getLogger(__name__)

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


class PurplelyTranslations(WpCategoryTemplate):
    base_url = ["https://purplelytranslations.com/"]
    language = "en"
    excluded_categories: Set[str] = {"updates", "art", "bl-misc"}

    category_search = True
    skip_locked_posts = True
    body_from_rest = True

    def initialize(self) -> None:
        super().initialize()
        self.cleaner.bad_css.update({".wpa", "a[data-type='page']"})
        self.cleaner.bad_text_regex.update({r"^\s*Advertisements\s*$"})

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

        author = sec.get("original author", "")
        if author:
            novel.author = author
        publisher = sec.get("original publisher", "")
        if publisher:
            novel.original_publisher = publisher
        synopsis = sec.get("novel synopsis", "").strip()
        if synopsis:
            novel.synopsis = synopsis

        chapters = sec.get("chapters", "").lower()
        translation = sec.get("translation", "").lower()
        if "completed" in chapters or "completed" in translation:
            novel.status = NovelStatus.completed.value
        elif "ongoing" in chapters or "ongoing" in translation:
            novel.status = NovelStatus.ongoing.value
