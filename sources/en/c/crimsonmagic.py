"""CrimsonMagic (crimsonmagic.me) — yuNS's English-translation WordPress blog.

Novel projects are pages: the catalog is the same-host, page-type links under
the site menu's "Novel Projects" subtree (external/game and manga menu entries
live elsewhere in the menu or off-host and never enter the catalog). A novel
page's ``.entry-content`` groups chapter-post links under plain-text volume
headings ("Volume 1:", "Book 1 – Little Lady:") with each volume's cover image
just before its heading; those become ``Volume`` objects (title and cover as
shown) with the chapters between headings. The Konosuba project page is a hub
whose series links ("Volumes 1-9", "Volume 10+", …) point at sub-pages using
the same grouped layout; those sub-pages are expanded one level, in page
order. A project page with no chapter links is a single-chapter story and is
read as one chapter at the page itself.

No author, status, genre or synopsis fields are shown on the Akashic page (it
is covers and volume lists only), so those stay empty there and volume
headings never leak into the synopsis. Credits ("Translator: … Editor(s): …")
head the chapter posts; they are parsed into ``translators``/``editors`` (from
the novel page when shown there, else from the earliest chapters that carry
them) and stripped from the body head. Prev/next nav paragraphs and the
trailing empty "Notes:"/"Updates:" scaffold are dropped; translator notes stay.
"""

import logging
import re
from typing import List, Optional, Set, Tuple
from urllib.parse import quote_plus, urlparse, urlunparse

from bs4.element import NavigableString

from lncrawl.core import (
    Chapter,
    CrawlerTemplate,
    Novel,
    NovelStatus,
    PageSoup,
    SearchResult,
)
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)

_CREDIT_RE = re.compile(
    r"^\s*(Translator|Translators|Translated by|Proofreader/QC|Proofreader|Edited by|Editor|Editors)"
    r"\s*[:：]\s*(.+?)\s*$",
    re.IGNORECASE,
)
_TRANSLATOR_LABELS = {"translator", "translators", "translated by"}
_VOLUME_HEAD_RE = re.compile(r"^(?:\([^)]*\)\s*)?(?:Volume|Book)\s+[\w][\w\s\-–+]*$", re.IGNORECASE)
_GROUP_HEAD_RE = re.compile(
    r"^(Main Series|Spin[\s\-]*off|Side Stor\w*|Drama CDs?\b)", re.IGNORECASE
)
_HUB_RE = re.compile(r"^Volumes?\s+\d+(?:\s*(?:[-–]\s*\d+|\+))?\s*$", re.IGNORECASE)
_ONWARDS_RE = re.compile(r"^Volumes?\s+\d+\s+Onwards$", re.IGNORECASE)
_ALSO_KNOWN_RE = re.compile(r"Also known as\.?\s*[:：]?\s*(.+)$", re.IGNORECASE)
_STATUS_RE = re.compile(r"^Status\s*[:：]\s*(.+)$", re.IGNORECASE)
_NAV_P_RE = re.compile(
    r"^\s*(Previous|Next)\s+Chapter(?:\s*\|\s*(Previous|Next)\s+Chapter)?\s*$",
    re.IGNORECASE,
)
_TAIL_LABEL_RE = re.compile(r"^(Notes|Updates)\s*[:：]?$", re.IGNORECASE)
_LOCKED_RE = re.compile(
    r"Premium Chapter Locked|This chapter is locked|unlock this chapter",
    re.IGNORECASE,
)
_STATUS = {
    "ongoing": NovelStatus.ongoing.value,
    "completed": NovelStatus.completed.value,
    "complete": NovelStatus.completed.value,
    "hiatus": NovelStatus.hiatus.value,
    "on hiatus": NovelStatus.hiatus.value,
}


def _clean(text: str) -> str:
    return " ".join(str(text).split())


def _names(value: str) -> List[str]:
    return [part.strip() for part in str(value).split(",") if part.strip()]


class CrimsonMagicCrawler(CrawlerTemplate):
    base_url = ["https://crimsonmagic.me/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    @property
    def _home(self) -> str:
        return self.scraper.origin.rstrip("/") + "/"

    def initialize(self) -> None:
        self.cleaner.bad_css.update([".sharedaddy", ".sd-block", ".jetpack-likes-widget-wrapper"])
        self._menu_cache: Optional[List[Tuple[str, str]]] = None
        self._chapter_urls: Set[str] = set()
        self._novel: Optional[Novel] = None

    # -- catalog (the "Novel Projects" menu subtree) -------------------- #

    def _menu_novels(self) -> List[Tuple[str, str]]:
        if self._menu_cache is not None:
            return self._menu_cache
        self._menu_cache = []
        home_host = urlparse(self._home).netloc
        soup = self.scraper.get_soup(self._home)
        for li in soup.select("li.menu-item-has-children"):
            head = li.find("a", href=True, recursive=False)
            if not head or _clean(head.get_text(" ", strip=True)).lower() != ("novel projects"):
                continue
            for a in li.find_all("a", href=True):
                href = str(a["href"])
                parsed = urlparse(href)
                if parsed.netloc and parsed.netloc != home_host:
                    continue
                if not parsed.path or parsed.path == "/":
                    continue
                url = self.absolute_url(href, page_url=self._home)
                title = _clean(a.get_text(" ", strip=True))
                entry = (title, url)
                if title and entry not in self._menu_cache:
                    self._menu_cache.append(entry)
        return self._menu_cache

    def search(self, query: str) -> List[SearchResult]:
        menu = self._menu_novels()
        by_url = {url.rstrip("/"): title for title, url in menu}
        found: List[SearchResult] = []
        try:
            soup = self.scraper.get_soup(f"{self._home}?s={quote_plus(query)}")
        except Exception as e:  # noqa: BLE001 -- site search is a bonus; the menu still answers
            logger.debug("CrimsonMagic site search failed: %s", e)
            soup = None
        if soup is not None:
            seen: Set[str] = set()
            for a in soup.select("article .entry-title a[href], .entry-title a[href]"):
                url = self.absolute_url(str(a["href"]), page_url=self._home).rstrip("/")
                if url in by_url and url not in seen:
                    seen.add(url)
                    found.append(SearchResult(title=by_url[url], url=url))
        if not found:
            needle = query.lower()
            found = [
                SearchResult(title=title, url=url) for title, url in menu if needle in title.lower()
            ]
        return found[:50]

    # -- novel ---------------------------------------------------------- #

    def read_novel(self, novel: Novel) -> None:
        soup = self.scraper.get_soup(novel.url)
        title_el = soup.select_one("h1.entry-title, article h1, h1")
        if not title_el:
            raise LNException(f"Not a CrimsonMagic novel page: {novel.url}")
        novel.title = _clean(title_el.get_text(" ", strip=True))
        entry = self._entry_of(soup)
        if not entry:
            raise LNException(f"No novel content at {novel.url}")

        self._novel = novel
        self._chapter_urls = set()
        first_cover, pre_group_plain, plain_texts = self._collect(entry, 0, set(), novel)

        # "Also known as" / Status lines, wherever on the page they sit
        # (per line: the Joshikousei note packs several <br> lines in one <p>)
        plain_lines = [
            line.strip().lstrip("*").strip()
            for text in plain_texts
            for line in text.split("\n")
            if line.strip()
        ]
        for line in plain_lines:
            m = _ALSO_KNOWN_RE.search(line)
            if m:
                value = m.group(1).strip().rstrip("*").strip()
                novel.alternative_titles = [
                    part.strip() for part in re.split(r"\s+and\s+", value) if part.strip()
                ]
                break
        novel.status = NovelStatus.unknown.value
        for line in plain_lines:
            m = _STATUS_RE.match(line)
            if m and m.group(1).strip().lower() in _STATUS:
                novel.status = _STATUS[m.group(1).strip().lower()]
                break

        self._parse_credits([text for text in plain_texts])

        if not novel.chapters:
            # single-chapter project page: the page itself is the only chapter
            novel.add_volume(id=1, title="")
            novel.add_chapter(id=1, title=novel.title, url=novel.url, volume=1)
            novel.cover_url = first_cover or ""
            novel.synopsis = ""
            return

        if novel.volumes:
            novel.cover_url = str(novel.volumes[0].get("cover_url") or first_cover or "")
        else:
            novel.cover_url = first_cover or ""

        synopsis: List[str] = []
        for text in pre_group_plain:
            cleaned = _clean(text)
            if not cleaned or _ALSO_KNOWN_RE.search(cleaned):
                continue
            lines = [ln.strip() for ln in text.split("\n") if ln.strip()]
            if lines and all(_CREDIT_RE.match(ln) for ln in lines):
                continue
            m = re.match(r"^Synopsis\s*[:：]\s*(.*)$", cleaned, re.IGNORECASE)
            synopsis.append(m.group(1) if m and m.group(1) else cleaned)
        novel.synopsis = "\n\n".join(synopsis)

        if not novel.translators and novel.chapters:
            # Credits head the chapter posts when the novel page shows none.
            # The first chapter may be a credit-less Prologue, so try the
            # first few chapters sequentially and stop at the first hit.
            for chapter in novel.chapters[:3]:
                try:
                    entry = self._entry_of(self.scraper.get_soup(chapter.url))
                    if not entry:
                        continue
                    known = (len(novel.translators), len(novel.editors))
                    self._parse_credits(
                        [p.get_text("\n", strip=True) for p in entry.find_all("p", recursive=False)]
                    )
                    if (len(novel.translators), len(novel.editors)) != known:
                        break
                except Exception as e:  # noqa: BLE001 -- credits are a metadata nicety, never fatal
                    logger.debug("CrimsonMagic credit lookup failed: %s", e)

    def _parse_credits(self, texts: List[str]) -> None:
        novel = self._novel
        if novel is None:
            return
        for text in texts:
            for line in str(text).split("\n"):
                m = _CREDIT_RE.match(line.strip())
                if not m:
                    continue
                label, value = m.group(1).lower(), m.group(2).strip()
                if label in _TRANSLATOR_LABELS:
                    novel.translators.extend(_names(value))
                else:
                    novel.editors.extend(_names(value))
        novel.translators = list(dict.fromkeys(novel.translators))
        novel.editors = list(dict.fromkeys(novel.editors))

    def _canonical(self, href: str) -> Optional[str]:
        absolute = self.absolute_url(href)
        parsed = urlparse(absolute)
        home = urlparse(self._home)
        if parsed.netloc and parsed.netloc != home.netloc:
            return None
        path = parsed.path or "/"
        if not path.endswith("/"):
            path += "/"
        return urlunparse((home.scheme or "https", home.netloc, path, "", parsed.query, ""))

    def _entry_of(self, soup: PageSoup) -> PageSoup:
        return soup.select_one("article.hentry .entry-content") or soup.select_one(".entry-content")

    def _collect(
        self, entry: PageSoup, depth: int, visited_hubs: Set[str], novel: Novel
    ) -> Tuple[Optional[str], List[str], List[str]]:
        """Walk one content block; append volumes/chapters to novel.

        Returns (first cover seen, plain paragraphs before any group heading,
        all plain paragraph texts) for the depth-0 page.
        """
        first_cover: Optional[str] = None
        pending_cover: Optional[str] = None
        pending_heading: Optional[str] = None
        pending_heading_cover: Optional[str] = None
        current_volume: Optional[int] = None
        heading_seen = False
        plain_texts: List[str] = []
        pre_group_plain: List[str] = []

        for p in entry.find_all(["p", "h1", "h2", "h3", "h4", "h5", "h6"], recursive=True):
            first_link = p.find("a", href=True)
            first_link_tag = first_link.tag if first_link else None
            elems = p.find_all(True)
            link_index = len(elems)
            if first_link_tag is not None:
                for idx, el in enumerate(elems):
                    if el.tag is first_link_tag:
                        link_index = idx
                        break
            for img in p.find_all("img"):
                if any(anc.name == "noscript" for anc in img.parents()):
                    continue
                img_tag = img.tag
                img_index = len(elems)
                for idx, el in enumerate(elems):
                    if el.tag is img_tag:
                        img_index = idx
                        break
                inside_first_link = first_link_tag is not None and any(
                    anc.tag is first_link_tag for anc in img.parents()
                )
                before_link = img_index < link_index or inside_first_link
                if not before_link:
                    continue
                url = image_url(self, img, novel.url)
                if url and url != pending_cover:
                    pending_cover = url
                    if first_cover is None:
                        first_cover = url

            heading = self._block_heading(p, first_link)
            if heading:
                pending_heading = heading
                pending_heading_cover = pending_cover
                pending_cover = None
                current_volume = None
                heading_seen = True

            for a in p.find_all("a", href=True):
                text = _clean(a.get_text(" ", strip=True))
                href = str(a["href"])
                if not text or href.startswith("#"):
                    continue
                url = self._canonical(href)
                if url is None or url.rstrip("/") == novel.url.rstrip("/"):
                    continue
                if _HUB_RE.match(text) or _ONWARDS_RE.match(text):
                    if depth == 0 and url not in visited_hubs:
                        visited_hubs.add(url)
                        sub_entry = self._entry_of(self.scraper.get_soup(url))
                        if sub_entry:
                            self._collect(sub_entry, depth + 1, visited_hubs, novel)
                        pending_heading = None
                        pending_heading_cover = None
                        current_volume = None
                    continue
                if re.search(r"\(manga\)", text, re.IGNORECASE):
                    continue
                if url in self._chapter_urls:
                    continue
                self._chapter_urls.add(url)
                if current_volume is None:
                    volume = novel.add_volume(
                        id=len(novel.volumes) + 1,
                        title=pending_heading or "",
                        cover_url=pending_heading_cover or "",
                    )
                    current_volume = volume.id
                novel.add_chapter(
                    id=len(novel.chapters) + 1,
                    title=text,
                    url=url,
                    volume=current_volume,
                )

            if p.name == "p" and not p.find("a", href=True):
                text = p.get_text("\n", strip=True)
                if text.strip():
                    plain_texts.append(text)
                    if not heading_seen and depth == 0:
                        pre_group_plain.append(text)
        return first_cover, pre_group_plain, plain_texts

    def _block_heading(self, block: PageSoup, first_link: PageSoup) -> Optional[str]:
        parts: List[str] = []
        if block.tag:
            first_link_tag = first_link.tag if first_link else None
            for node in block.tag.descendants:
                if first_link_tag is not None and node is first_link_tag:
                    break
                if isinstance(node, NavigableString):
                    parent = getattr(node, "parent", None)
                    if parent is not None and getattr(parent, "name", None) != "noscript":
                        parts.append(str(node))
        pre = _clean("".join(parts))
        if pre and len(pre) <= 70:
            candidate = pre.rstrip(":").strip()
            if _VOLUME_HEAD_RE.match(candidate):
                return candidate
        for strong in block.find_all("strong"):
            text = _clean(strong.get_text(" ", strip=True))
            if not text or len(text) > 80:
                continue
            candidate = text.rstrip(":").strip()
            if _VOLUME_HEAD_RE.match(candidate) or _GROUP_HEAD_RE.match(candidate):
                return candidate
        if pre and len(pre) <= 70 and _GROUP_HEAD_RE.match(pre):
            return pre.split(":", 1)[0].strip()
        return None

    # -- chapter -------------------------------------------------------- #

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(chapter.url)
        if soup.select_one("form.post-password-form"):
            raise LNException(
                f"Password-protected chapter (password form, not downloadable): {chapter.url}"
            )
        entry = self._entry_of(soup)
        if not entry:
            raise LNException(f"No chapter body at {chapter.url}")
        if _LOCKED_RE.search(entry.get_text(" ", strip=True)[:3000]):
            raise LNException(f"Locked chapter: {chapter.url}")

        # credit lines head the post; they live in novel metadata, not the body
        for p in list(entry.find_all("p", recursive=False)):
            lines = [ln.strip() for ln in p.get_text("\n").split("\n") if ln.strip()]
            if not lines:
                # Empty or image-only lead paragraph (e.g. the cover image):
                # skip past it without dropping it -- credits may follow it.
                continue
            if all(_CREDIT_RE.match(ln) for ln in lines):
                p.decompose()
                continue
            break

        for p in list(entry.find_all("p")):
            if _NAV_P_RE.match(_clean(p.get_text(" ", strip=True))):
                p.decompose()

        # trailing empty "Notes:"/"Updates:" scaffold (real notes stay)
        for p in reversed(list(entry.find_all("p"))):
            text = _clean(p.get_text(" ", strip=True))
            if not text:
                continue
            if _TAIL_LABEL_RE.match(text):
                p.decompose()
                continue
            break

        chapter.body = self.cleaner.extract_contents(entry)
