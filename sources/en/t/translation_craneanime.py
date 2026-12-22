from __future__ import annotations

from html import unescape
import logging
import re
from typing import Any, Optional, cast
from urllib.parse import quote_plus, urlparse

from bs4 import BeautifulSoup, Tag

from lncrawl.core import Chapter, Novel, SearchResult, SoupTemplate, Volume
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)

_HOME = "https://translation.craneanime.xyz/"
_CHAPTER_RE = re.compile(r"^(chapter|prologue|epilogue|extra)\b", re.IGNORECASE)
_HEADING_RE = re.compile(r"^(act|arc)\s+\d+\b", re.IGNORECASE)
_FIELD_RE = re.compile(
    r"^(english title|englisth title|japanese title|author|artist)\s*:\s*(.*)$",
    re.IGNORECASE,
)
_LOCK_RE = re.compile(r"must be a member of[^.]*patreon|unlock with patreon", re.IGNORECASE)
_NAV_TEXTS = {"toc", "previous chapter", "next chapter"}
_PLACEHOLDER_RE = re.compile(r"placeholder|default|no-?image", re.IGNORECASE)


class CraneanimeCrawler(SoupTemplate):
    base_url = ["https://translation.craneanime.xyz/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    def _soup(self, url: str, **kwargs: object) -> BeautifulSoup:
        return BeautifulSoup(self.scraper.get(url, **kwargs).content, "lxml")

    # -- catalog (header menu) ----------------------------------------- #

    def _catalog(self) -> list[SearchResult]:
        soup = self._soup(_HOME)
        out: list[SearchResult] = []
        seen: set[str] = set()
        for li in soup.select("nav.main-navigation li.menu-item-has-children"):
            for a in li.select("ul.sub-menu a[href]"):
                url = self.absolute_url(str(a["href"]))
                title = a.get_text(" ", strip=True)
                if url and title and url not in seen:
                    seen.add(url)
                    out.append(SearchResult(title=title, url=url))
        if not out:
            raise LNException("No novel links in the header menu")
        return out

    def search(self, query: str) -> list[SearchResult]:
        terms = [t for t in query.lower().split() if t]
        if not terms:
            return []
        catalog = self._catalog()
        matched = {r.url.rstrip("/") for r in catalog if all(t in r.title.lower() for t in terms)}
        titles: dict[str, str] = {}
        # The menu titles are short ("Novice Alchemist"); the novels' long
        # English/Japanese titles only match through the WordPress search.
        # Keep its hits that are catalog novels (this drops the
        # Gallery/Library pages, which the search also returns).
        try:
            data = self.scraper.get_json(
                f"{_HOME}wp-json/wp/v2/search"
                f"?search={quote_plus(query.replace(chr(39), chr(8217)))}"
                "&type=post&subtype=page&per_page=100"
            )
        except Exception as e:
            logger.info("WordPress search unavailable: %s", e)
            data = None
        catalog_urls = {r.url.rstrip("/") for r in catalog}
        if isinstance(data, list):
            for item in data:
                if not isinstance(item, dict):
                    continue
                url = str(item.get("url") or "").rstrip("/")
                if url not in catalog_urls:
                    continue
                matched.add(url)
                raw_title = item.get("title")
                if isinstance(raw_title, dict):
                    raw_title = raw_title.get("rendered")
                title = re.sub(r"\s+", " ", unescape(str(raw_title or ""))).strip()
                if title:
                    titles[url] = title
        return [
            SearchResult(title=titles.get(r.url.rstrip("/"), r.title), url=r.url)
            for r in catalog
            if r.url.rstrip("/") in matched
        ][:50]

    # -- novel --------------------------------------------------------- #

    @staticmethod
    def _fields(article: Tag) -> tuple[dict[str, list[str]], list[str]]:
        """Labelled metadata lines and the synopsis paragraphs after them."""
        fields: dict[str, list[str]] = {}
        synopsis: list[str] = []
        past_meta = False
        for p in article.find_all("p"):
            lines = [
                line.strip()
                for line in p.get_text("\n").split("\n")
                if line.strip() and line.strip() != "\xa0"
            ]
            if not lines:
                continue
            m = _FIELD_RE.match(lines[0])
            if m:
                past_meta = True
                values = ([m.group(2).strip()] if m.group(2).strip() else []) + lines[1:]
                fields.setdefault(m.group(1).lower(), []).extend(values)
                continue
            if not past_meta:
                continue
            if p.find("a", href=re.compile(r"gallery", re.IGNORECASE)):
                break
            if p.find("a", href=True):
                continue
            text = p.get_text(" ", strip=True)
            if text:
                synopsis.append(text)
        return fields, synopsis

    @staticmethod
    def _author(lines: list[str]) -> str:
        """'JP name / Romanized' -> the romanized name; a lone name stays as is."""
        value = " ".join(lines).strip()
        if " / " in value:
            value = value.rsplit(" / ", 1)[-1].strip()
        return value

    def read_novel(self, novel: Novel) -> None:
        self.novel_url = novel.url
        soup = self._soup(novel.url)
        article = (
            soup.select_one("article.entry")
            or soup.select_one("main article")
            or soup.select_one("main")
        )
        if article is None:
            raise LNException(f"No article on {novel.url}")

        h1 = soup.select_one("h1.entry-title") or article.select_one("h1")
        short_title = h1.get_text(" ", strip=True) if h1 else ""
        fields, synopsis = self._fields(article)

        english = " ".join(
            fields.get("english title") or fields.get("englisth title") or []
        ).strip()
        novel.title = english or short_title
        novel.language = self.language
        if not novel.title:
            raise LNException(f"No title on {novel.url}")

        alt: list[str] = []
        for cand in [short_title, *(fields.get("japanese title") or [])]:
            cand = cand.strip()
            if cand and cand != novel.title and cand not in alt:
                alt.append(cand)
        novel.alternative_titles = alt
        novel.author = self._author(fields.get("author") or [])
        novel.synopsis = "\n".join(synopsis)
        novel.status = "Unknown"

        for img in article.find_all("img"):
            cover = image_url(self, cast(Any, img))
            if cover and not _PLACEHOLDER_RE.search(cover) and not cover.startswith("data:"):
                novel.cover_url = cover
                break

        self._load_chapters(article, novel)
        if not novel.chapters:
            raise LNException(f"No chapters available for {novel.url}")

    def _load_chapters(self, article: Tag, novel: Novel) -> None:
        novel_host = urlparse(novel.url).netloc
        volumes: list[Volume] = []
        current: Optional[Volume] = None
        seen: set[str] = set()

        def start_volume(title: str) -> Volume:
            nonlocal current
            title = re.sub(r"\s+", " ", title).strip()
            if current is not None and current.title == title:
                return current
            current = Volume(id=len(volumes) + 1, title=title)
            volumes.append(current)
            return current

        for el in article.descendants:
            if not isinstance(el, Tag):
                continue
            # Group heading: a tabindex anchor without href (classic TOCs and
            # Elementor toggle titles both use this shape).
            if el.name == "a" and not el.get("href") and el.get("tabindex") == "0":
                title = el.get_text(" ", strip=True)
                if title:
                    start_volume(title)
                continue
            # Group heading: plain <strong>Act/Arc N ...</strong> in its own paragraph.
            if el.name == "strong":
                parent = el.parent
                if (
                    isinstance(parent, Tag)
                    and parent.name == "p"
                    and not parent.find("a", href=True)
                ):
                    title = el.get_text(" ", strip=True)
                    if _HEADING_RE.match(title):
                        start_volume(title)
                continue
            if el.name != "a" or not el.get("href"):
                continue
            url = self.absolute_url(str(el["href"]))
            text = re.sub(r"\s+", " ", el.get_text(" ", strip=True)).strip()
            if (
                not url
                or url in seen
                or urlparse(url).netloc != novel_host
                or not _CHAPTER_RE.match(text)
            ):
                continue
            seen.add(url)
            volume = (
                current
                if current is not None
                else start_volume("Prologue" if text.lower().startswith("prologue") else "Volume 1")
            )
            novel.chapters.append(
                Chapter(
                    id=len(novel.chapters) + 1,
                    url=url,
                    title=text,
                    volume=volume.id,
                )
            )

        # Drop heading-only volumes and renumber the rest sequentially.
        used = [v for v in volumes if any(c.volume == v.id for c in novel.chapters)]
        remap = {v.id: i + 1 for i, v in enumerate(used)}
        for v in used:
            v.id = remap[v.id]
        for c in novel.chapters:
            c.volume = remap.get(c.volume or 0)
        novel.volumes = used

    # -- body ---------------------------------------------------------- #

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self._soup(chapter.url)
        content = soup.select_one(".entry-content")
        if content is None:
            raise LNException(f"No chapter body at {chapter.url}")

        if _LOCK_RE.search(content.get_text(" ", strip=True)):
            raise LNException(f"Patreon-gated chapter: {chapter.url}")

        for bad in content.select("script, style, iframe, form, .wp-post-navigation, .wpulike"):
            bad.extract()
        for p in content.find_all("p"):
            text = p.get_text(" ", strip=True)
            if text.lower() in _NAV_TEXTS or "gain access to" in text.lower():
                p.extract()

        chapter.body = self.cleaner.extract_contents(content)
