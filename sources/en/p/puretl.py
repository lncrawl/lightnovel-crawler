# -*- coding: utf-8 -*-
import logging
import re
from typing import Any, Iterable, List, Optional, Tuple
from urllib.parse import quote_plus, urlparse

from bs4 import Tag

from lncrawl.core import Chapter, Novel, PageSoup, SearchResult, SoupTemplate
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)

_CLEAN_RE = re.compile(r"\s+")
_FIELD_RE = re.compile(
    r"^(Author|Alternative(?: Titles?)?|Translator(?:s)?|Editor(?:s)?|"
    r"Genres?|Tags?|Status)\s*:\s*(.*)$",
    re.IGNORECASE | re.DOTALL,
)
_TAGS_STATUS_RE = re.compile(r"^Tags?\s*:\s*(.*?)\s*Status\s*:\s*(.+)$", re.IGNORECASE | re.DOTALL)
_CHAPTER_NUM_RE = re.compile(r"chapter\s*(\d+(?:\.\d+)?)", re.IGNORECASE)
_PREFIX_RE = re.compile(r"^(chapter|ch\.?)\b", re.IGNORECASE)
_PUNCT_RE = re.compile(r"^[\s)\].,;:]*$")
_WATERMARK_RE = re.compile(
    r"hosted on puretl\.com|do not repost|turning off adblock", re.IGNORECASE
)
_NAV_RE = re.compile(r"\bBack\b.*\bIndex\b.*\bNext\b", re.IGNORECASE | re.DOTALL)
_NAV_TAIL_RE = re.compile(r"\bIndex\s+Next\.?$")
_ADULT = {"adult", "smut", "erotica", "hentai", "r18", "r-18"}
_NOT_NOVELS = {
    "blog",
    "cart",
    "contact-me",
    "disclaimer",
    "login",
    "novel-shop",
    "privacy-policy",
    "search",
    "tos",
    "translations",
    "updates",
}
_STATUS = {
    "completed": "Completed",
    "complete": "Completed",
    "end": "Completed",
    "ongoing": "Ongoing",
    "updating": "Ongoing",
    "hiatus": "Hiatus",
    "on hold": "Hiatus",
    "dropped": "Cancelled",
    "cancelled": "Cancelled",
    "canceled": "Cancelled",
}


def _clean(text: str) -> str:
    return _CLEAN_RE.sub(" ", text or "").strip()


def _split_values(text: str) -> List[str]:
    parts = [v.strip().strip(",") for v in re.split(r",|;", text or "")]
    return [v for v in dict.fromkeys(parts) if v]


def _parse_status(text: str) -> str:
    word = _clean(text).lower()
    if word in _STATUS:
        return _STATUS[word]
    base = re.sub(r"\s*\([^)]*\)\s*$", "", word).strip().rstrip(".")
    if base in _STATUS:
        return _STATUS[base]
    for key in sorted(_STATUS, key=len, reverse=True):
        if word.startswith(key) and word[len(key) : len(key) + 1] in {" ", "("}:
            return _STATUS[key]
    return "Unknown"


class PureTL(SoupTemplate):
    base_url = ["https://puretl.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    def search(self, query: str) -> Iterable[SearchResult]:
        soup = self.scraper.get_soup(f"{self.base_url[0]}search?q={quote_plus(query)}")
        out: List[SearchResult] = []
        for item in soup.select(".search-result[data-url]"):
            path = urlparse(str(item.get("data-url") or "")).path
            parts = [p for p in path.split("/") if p]
            if len(parts) != 1 or parts[0] in _NOT_NOVELS:
                continue
            title_tag = item.select_one(".sqs-title")
            title = _clean(title_tag.text if title_tag else "")
            if not title:
                continue
            out.append(
                SearchResult(
                    title=title,
                    url=self.absolute_url(path),
                    info="",
                    cover=image_url(self, item.select_one("img")) or None,
                )
            )
        return out[:50]

    def read_novel(self, novel: Novel) -> None:
        soup = self.scraper.get_soup(novel.url)
        main = soup.select_one("main") or soup
        sections = main.select("section.page-section")
        head = sections[0] if sections else main

        title_tag = head.select_one("h1") or soup.select_one("h1")
        novel.title = _clean(title_tag.text if title_tag else "")

        cover = image_url(self, head.select_one(".sqs-block-image img"))
        if not cover:
            og = soup.select_one('meta[property="og:image"]')
            if og and og.get("content"):
                cover = self.absolute_url(str(og.get("content")))
        novel.cover_url = cover or ""

        synopsis_blocks: List[PageSoup] = []
        for block in head.select(".sqs-block-html"):
            content = block.select_one(".sqs-html-content") or block
            text = _clean(content.text)
            if not text:
                continue
            content_h1 = content.select_one("h1")
            if (
                title_tag
                and content_h1
                and title_tag.tag is not None
                and content_h1.tag is title_tag.tag
            ):
                continue
            tags_status = _TAGS_STATUS_RE.match(text)
            if tags_status:
                novel.tags = _split_values(tags_status.group(1))
                novel.status = _parse_status(tags_status.group(2))
                continue
            field = _FIELD_RE.match(text)
            if field:
                label = field.group(1).lower()
                values = _split_values(_clean(field.group(2)))
                if label.startswith("author") and values:
                    novel.author = ", ".join(values)
                elif label.startswith("alternative") and values:
                    novel.alternative_titles = values
                elif label.startswith("translator") and values:
                    novel.translators = values
                elif label.startswith("editor") and values:
                    novel.editors = values
                elif label.startswith("genre"):
                    novel.genres = values
                elif label.startswith("tag"):
                    novel.tags = values
                elif label.startswith("status") and values:
                    novel.status = _parse_status(values[0])
                continue
            synopsis_blocks.append(content)
        if synopsis_blocks:
            best = max(synopsis_blocks, key=lambda b: len(_clean(b.text)))
            novel.synopsis = self.cleaner.extract_contents(best)
        if any(t.casefold() in _ADULT for t in (*novel.genres, *novel.tags)):
            novel.is_adult = True

        entries = [
            (self._bare_title(t, novel.title), u) for t, u in self._chapter_links(main, novel.url)
        ]
        nums = [float(m.group(1)) for title, _ in entries if (m := _CHAPTER_NUM_RE.search(title))]
        if len(nums) >= 2 and nums[0] > nums[-1]:
            entries.reverse()
        for title, url in entries:
            novel.add_chapter(title=title, url=url)
        if not novel.chapters:
            raise LNException(f"No chapters found at {novel.url}")

    def _bare_title(self, title: str, novel_title: str) -> str:
        name = (novel_title or "").strip()
        if name and title[: len(name)].lower() == name.lower():
            rest = title[len(name) :].lstrip(" -\u2013:|")
            if rest:
                return rest[0].upper() + rest[1:]
        m = re.match(r"^.{2,80}?\s+[-\u2013:]?\s*(chapter\s+\d.*)$", title, re.IGNORECASE)
        if m and not title.lower().startswith("chapter"):
            rest = m.group(1)
            return rest[0].upper() + rest[1:]
        return title

    def _chapter_links(self, main: PageSoup, novel_url: str) -> List[Tuple[str, str]]:
        parts = [p for p in urlparse(novel_url).path.split("/") if p]
        if not parts:
            return []
        slug = parts[0]
        out: List[Tuple[str, str]] = []
        seen = set()
        for a in main.select("a[href]"):
            href = str(a.get("href") or "")
            parsed = urlparse(href)
            codes = [p for p in parsed.path.split("/") if p]
            if len(codes) != 2 or codes[0] != slug or parsed.query:
                continue
            if codes[1] in {"category", "tag"}:
                continue
            url = self.absolute_url(href)
            if url in seen:
                continue
            seen.add(url)
            out.append((self._link_title(a), url))
        return out

    @staticmethod
    def _link_title(a: PageSoup) -> str:
        a_tag = a.tag
        if a_tag is None:
            return _clean(a.text)
        container = a_tag.find_parent(["p", "li"]) or a_tag.parent
        if not isinstance(container, Tag):
            return _clean(a.text)

        def _owner(string: Any) -> Optional[Tag]:
            node = getattr(string, "parent", None)
            while isinstance(node, Tag):
                if node.name == "a" and node.get("href"):
                    return node
                if any("date" in str(c).lower() for c in node.get("class") or []):
                    return None
                if node is container:
                    break
                node = node.parent
            return None

        before = ""
        link_text = ""
        after = ""
        state = 0
        for string in container.strings:
            owner = _owner(string)
            if owner is a_tag:
                state = max(state, 1)
                link_text += str(string)
            elif owner is not None:
                if state == 0:
                    before = ""
                else:
                    break
            elif state == 0:
                before += str(string)
            else:
                after += str(string)
                state = 2
        if not _PREFIX_RE.match(_clean(before)):
            before = ""
        suffix = after if _PUNCT_RE.match(after) else ""
        title = _clean(before + link_text + suffix)
        if title and not _CHAPTER_NUM_RE.search(title):
            base = ""
            for string in container.strings:
                if _owner(string) is not None:
                    break
                base += str(string)
            base = _clean(base).rstrip("(").strip()
            if _PREFIX_RE.match(base) and _CHAPTER_NUM_RE.search(base):
                title = f"{base} {title}"
        return title or _clean(a.text)

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(self.build_chapter_url(chapter))
        if soup.select_one('input[type="password"]'):
            raise LNException(f"Password-locked chapter: {chapter.url}")
        container = (
            soup.select_one(".blog-item-content")
            or soup.select_one("article.hentry .sqs-layout")
            or soup.select_one("main")
        )
        if not container:
            raise LNException(f"No chapter body at {chapter.url}")
        parts: List[str] = []
        for block in container.select(".sqs-block-html"):
            content = block.select_one(".sqs-block-content") or block
            text = _clean(content.text)
            if not text or _WATERMARK_RE.search(text):
                continue
            if len(text) < 80 and (_NAV_RE.search(text) or _NAV_TAIL_RE.search(text)):
                continue
            parts.append(self.cleaner.extract_contents(content))
        if not parts:
            raise LNException(f"No chapter body at {chapter.url}")
        chapter.body = "\n".join(parts)
