"""Tseirp Translations (tseirptranslations.com) - WordPress, REST API.

Each novel is a WP category; chapters are its posts, served through the
REST API with ``.html`` permalinks and full ``content.rendered`` (the
chapter's "Part N, Volume N / Chapter NNNN / Translator: Tseirp" header
and its "Previous | Main | Next" tail are stripped). REST titles are codes
("WM V1C0001"), so the novel's TOC page (the WP page at
``/<category-slug>/``, or the supplied novel URL when it is such a page)
enriches them when its chapter links match the REST list: link text
becomes the title and the collapsible headings become volumes. Chapters
the TOC does not list keep a REST-derived "Chapter N" title. The TOC page
also gives author, alternative titles, synopsis and cover; the category
description ("English Translation of ~...~") is not a synopsis and is
dropped. Chapters absent from the TOC fall back to the volume of the
preceding listed chapter.
"""

from html import unescape
import logging
import re
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

from lncrawl.core import Chapter, Novel, PageSoup, Volume
from lncrawl.templates.wpcategory import WpCategoryTemplate

logger = logging.getLogger(__name__)

_CODE_RE = re.compile(r"[Vv](\d+)\s*[Cc](\d+)")
_PART_RE = re.compile(r"^Part\b.*\bVolume\b", re.IGNORECASE)
_CH_HDR_RE = re.compile(r"^Chapter\s+\d", re.IGNORECASE)
_TRANSLATOR_RE = re.compile(r"^Translator\s*:", re.IGNORECASE)
_PREV_RE = re.compile(r"^Previous\b", re.IGNORECASE)
_AUTHOR_RE = re.compile(r"^Author\s*:\s*(.+)$", re.IGNORECASE)
_SKIP_RE = re.compile(r"^(Illustrator|Raws?)\s*:", re.IGNORECASE)
_STOP_RE = re.compile(r"^\*(View illustrations|EPUBs?|Please support)\b", re.IGNORECASE)
_PAREN_RE = re.compile(r"\(([^)]+)\)\s*$")
_CJK_RE = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff]")


def _clean(text: str) -> str:
    return " ".join(text.replace("\xa0", " ").split())


def _url_slug(url: str) -> str:
    """Basename of the URL path, with any trailing ``.html`` stripped.

    TOC links switch between dated (``/2021/02/wm-v1c0001.html``) and
    short (``/wm-v2c0379``) forms while REST chapter links are always
    dated, so TOC and chapter URLs only meet on this normalised slug.
    """
    slug = urlparse(url).path.rstrip("/").rsplit("/", 1)[-1]
    if slug.endswith(".html"):
        slug = slug[:-5]
    return slug


def _code_title(chapter: Chapter) -> Optional[int]:
    """Turn a coded title ("WM V1C0001") into "Chapter 1"; return its volume."""
    m = _CODE_RE.search(chapter.title or "")
    if m is None:
        slug = urlparse(chapter.url).path.rsplit("/", 1)[-1]
        m = _CODE_RE.search(slug)
    if m is None:
        return None
    chapter.title = f"Chapter {int(m.group(2) or 0)}"
    return int(m.group(1) or 0)


class TseirpTranslationsCrawler(WpCategoryTemplate):
    base_url = ["https://www.tseirptranslations.com/"]
    language = "en"

    excluded_categories = WpCategoryTemplate.excluded_categories | {
        "reviews",  # review posts, not a novel
    }

    category_search = True
    skip_locked_posts = True
    body_from_rest = True

    def initialize(self) -> None:
        super().initialize()
        self._novel_soup: PageSoup = PageSoup()

    def parse_extra_metadata(self, soup: PageSoup, novel: Novel) -> None:
        self._novel_soup = soup

    def read_novel(self, novel: Novel) -> None:
        super().read_novel(novel)
        self.parse_novel_extras(self._category, self._novel_soup, novel)

    def _apply_code_volumes(self, novel: Novel) -> None:
        volumes: Dict[int, str] = {}
        for ch in novel.chapters:
            vol = _code_title(ch)
            if vol is not None:
                volumes.setdefault(vol, f"Volume {vol}")
                ch.volume = vol
        if volumes:
            novel.volumes = [Volume(id=vol, title=title) for vol, title in sorted(volumes.items())]

    def _apply_toc(self, soup: PageSoup, novel: Novel) -> None:
        """Titles/volumes from the TOC page, only when it matches this novel."""
        toc: Dict[str, Any] = {}
        current: Optional[str] = None
        for el in soup.find_all(True):
            if el.name == "span" and "collapseomatic" in str(el.get("class") or "").split():
                text = _clean(el.get_text(" ", strip=True))
                if text.lower().startswith("upcoming"):
                    break
                current = text or current
            elif el.name == "a":
                slug = _url_slug(str(el.get("href") or ""))
                title = _clean(el.get_text(" ", strip=True))
                if slug and title and slug not in toc:
                    toc[slug] = (title, current)
        if not novel.chapters or not toc:
            self._apply_code_volumes(novel)
            return
        slugs = [_url_slug(ch.url) for ch in novel.chapters]
        hits = sum(1 for s in slugs if s in toc)
        if hits < max(1, len(slugs) // 10):
            logger.info(
                "TOC page matches only %d of %d chapters; titles left as-is",
                hits,
                len(slugs),
            )
            self._apply_code_volumes(novel)
            return
        names: Dict[str, int] = {}
        last: Optional[str] = None
        for ch, slug in zip(novel.chapters, slugs):
            entry = toc.get(slug)
            if entry is not None:
                ch.title = entry[0]
                if entry[1]:
                    last = entry[1]
            else:
                _code_title(ch)
            if last is not None:
                names.setdefault(last, len(names) + 1)
                ch.volume = names[last]
        if names:
            first_id = next(iter(names.values()))
            known = set(names.values())
            for ch in novel.chapters:
                if ch.volume not in known:
                    ch.volume = first_id
            novel.volumes = [Volume(id=vol_id, title=name) for name, vol_id in names.items()]

    def parse_novel_extras(self, cat: Dict[str, Any], soup: PageSoup, novel: Novel) -> None:
        if cat.get("description"):
            text = _clean(unescape(re.sub(r"<[^>]+>", " ", str(cat["description"]))))
            # "English Translation of ~Title~ ~raw title~" is not a blurb.
            novel.synopsis = "" if text.lower().startswith("english translation of") else text
        slug = str(cat.get("slug") or novel.url.rstrip("/").split("/")[-1])
        candidates: List[str] = []
        segments = urlparse(novel.url).path.strip("/").split("/")
        if len(segments) == 1 and segments[0]:
            candidates.append(f"{self.home_url}{segments[0]}/")
        candidates.append(f"{self.home_url}{slug}/")
        page: Optional[PageSoup] = None
        for url in dict.fromkeys(candidates):
            try:
                found = self.scraper.get_soup(url)
            except Exception as e:
                logger.info("Novel page %s unavailable: %s", url, e)
                continue
            entry_found = found.select_one(".entry-content")
            # A redirect to a listing also has an entry-content; only a page
            # with collapsible TOC headings or an Author line is the novel page.
            if entry_found and (
                found.select_one("span.collapseomatic")
                or re.search(r"\bAuthor\s*:", entry_found.get_text(" ", strip=True)[:4000])
            ):
                page = found
                break
        if page is None:
            self._apply_code_volumes(novel)
            return
        entry = page.select_one(".entry-content")
        if not entry:
            self._apply_code_volumes(novel)
            return

        novel.translators = ["Tseirp"]  # the site's chapter-header credit
        for img in entry.find_all("img"):
            cover = self.image_url(img)
            if (
                cover
                and "gravatar" not in cover
                and "avatar" not in str(img.get("class") or "").split()
            ):
                novel.cover_url = cover
                break

        alt_titles: List[str] = []
        synopsis: List[str] = []
        before_author = True
        for el in entry.find_all(recursive=False):
            if el.select_one("span.collapseomatic") or el.select_one("a[href$='.html']"):
                break
            if el.name == "ul":
                block = "\n".join(_clean(li.get_text(" ", strip=True)) for li in el.find_all("li"))
                if block.strip():
                    synopsis.append(block)
                continue
            text = _clean(el.get_text(" ", strip=True))
            if not text or _STOP_RE.match(text):
                if text and _STOP_RE.match(text):
                    break
                continue
            author = _AUTHOR_RE.match(text)
            if author:
                novel.author = (author.group(1) or "").strip()
                before_author = False
                continue
            if before_author:
                paren = _PAREN_RE.search(text)
                if paren and (paren.group(1) or "").strip() != novel.title:
                    alt_titles.append((paren.group(1) or "").strip())
                elif _CJK_RE.search(text):
                    alt_titles.append(
                        re.sub(
                            r"(?<=[\u3040-\u30ff\u3400-\u9fff])\s+(?=[\u3040-\u30ff\u3400-\u9fff])",
                            "",
                            text,
                        )
                    )
                continue
            if _SKIP_RE.match(text):
                continue
            synopsis.append(text)
        novel.alternative_titles = list(
            dict.fromkeys(t for t in alt_titles if t and t != novel.title)
        )
        if synopsis:
            novel.synopsis = "\n\n".join(synopsis)
        self._apply_toc(page, novel)

    def parse_chapter_body(self, soup: PageSoup, chapter: Chapter) -> None:
        if not soup:
            return
        for p in list(soup.find_all("p"))[:4]:
            text = p.get_text(" ", strip=True)
            if _PART_RE.match(text) or _CH_HDR_RE.match(text) or _TRANSLATOR_RE.match(text):
                p.decompose()
        for p in soup.find_all("p"):
            if _PREV_RE.match(p.get_text(" ", strip=True)):
                p.decompose()
        super().parse_chapter_body(soup, chapter)
