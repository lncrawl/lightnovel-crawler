"""asterlistranslations.wixsite.com/home (Asterlis Translations) — English translations on a classic Wix site (server-rendered HTML).

Catalog: the /home/novels index. Each entry is a heading followed by a "Read" link to the novel page; the entry's cover image sits just before its heading. The index is not complete (at least one novel page with chapters is missing from it), so the catalog also walks the static-page inventory carried by the index page itself (the wix-viewer-model ``pagesMap``/``pageUriSEO`` entries) and keeps every candidate page whose main container carries a "Releases:" block with at least one chapter link; search filters that catalog locally.

Novel pages keep their text in Wix rich-text blocks inside #PAGES_CONTAINER: the title block, the synopsis block, then a "Releases:" block whose following links are the novel's chapters in reading order. Chapter titles come from those link texts (page slugs do not always match them).

Chapters come in two page kinds: static pages, whose body is the large rich-text block after the title block, and blog posts under /home/post/, whose body is the post-description of the post itself. Translator notes (TL/N:) inside the text are kept, including a TL/N sitting directly before the trailing sign-off. Trailing site boilerplate (the ****** do-not-repost line, Discord/recruiting promo, the sign-off and any image block it introduces) is stripped.

The novel pages show no author, status or tags, so none are reported. Every release is a plain link: no locked or MTL-labelled chapters were found.
"""

import json
import logging
import re
from typing import Any, Dict, List, Optional, Set, Tuple, Union

from lncrawl.core import Chapter, CrawlerTemplate, Novel, PageSoup, SearchResult
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)

_HOME = "https://asterlistranslations.wixsite.com/home"
_NOVELS_URL = f"{_HOME}/novels"
_MAIN_SELECTOR = "#PAGES_CONTAINER"
_RICH_TEXT = "[data-testid='richTextElement']"
# Site trailer lines (sign-off boilerplate, not story): a bare separator, the
# do-not-repost notice, or a Discord/recruiting promo.
_TRAILER_RE = re.compile(
    r"^\*+$"
    r"|do not repost|do not copy"
    r"|\bjoin our discord\b|\bdiscord\b[^\n]*(?:update|notified|apply|hangout|join)"
    r"|\bcurrently recruiting\b"
    r"|hope you enjoyed|thank you for your support|thank you for reading",
    re.IGNORECASE,
)
# The index alone lists 10 novels; fewer than this in a warm build means the
# scrape went wrong, not that the site shrank -- refuse a partial catalog.
_MIN_NOVELS = 5
# A paragraph shorter than this (characters) is a candidate trailer-zone
# short; a longer one anchors the story text before the trailer block.
_TRAILER_SHORT_CHARS = 160
# Trailer lines sit within a run of at most this many short paragraphs of
# each other; a longer run of short paragraphs is story dialogue.
_TRAILER_GAP_MAX = 6
# pagesMap slugs of static chapter pages ("...-prologue", "...-chapter-2",
# "...-ch0", "introduction-part-1"): never novel-page candidates.
_CHAPTER_SLUG_RE = re.compile(r"-(?:prologue|chapter(?:-\d+)?|ch\d+|part-\d+)$")
# pagesMap slugs of the site's own furniture pages, not novels.
_UTILITY_SLUG_RE = re.compile(
    r"^(?:home|blog|post|forum(?:-.*)?|my-account|settings|notifications"
    r"|profile(?:-\d+)?|followers|members|contact-us)$"
)


def _clean_text(el: Union[PageSoup, str]) -> str:
    text = el if isinstance(el, str) else el.get_text(" ")
    return " ".join(text.replace("\u200b", " ").split())


class AsterlisTranslationsCrawler(CrawlerTemplate):
    base_url = ["https://asterlistranslations.wixsite.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    def initialize(self) -> None:
        self._catalog_data: Optional[List[Dict[str, Any]]] = None

    @staticmethod
    def _main(soup: PageSoup) -> PageSoup:
        return soup.select_one(_MAIN_SELECTOR) or soup.body or soup

    @classmethod
    def _rich_texts(cls, scope: PageSoup) -> List[PageSoup]:
        return [el for el in scope.select(_RICH_TEXT) if _clean_text(el)]

    def _release_links(self, main: PageSoup) -> List[Tuple[str, str]]:
        """(title, url) chapter links after the "Releases:" block, in order."""
        links: List[Tuple[str, str]] = []
        seen: Set[str] = set()
        in_releases = False
        for el in main.find_all(True):
            if el.name == "div" and el.get("data-testid") == "richTextElement":
                if _clean_text(el).startswith("Releases"):
                    in_releases = True
                continue
            if in_releases and el.name == "a" and el.get("href"):
                url = self.absolute_url(el["href"])
                link_title = _clean_text(el)
                if url and link_title and url not in seen:
                    seen.add(url)
                    links.append((link_title, url))
        return links

    # -- catalog ------------------------------------------------------- #

    @staticmethod
    def _raise_if_challenge(soup: PageSoup) -> None:
        if "just a moment" in soup.get_text()[:2048].lower():
            raise LNException("Catalog page is a bot challenge")

    def _listed_novels(self, soup: PageSoup) -> List[Dict[str, Any]]:
        """Novels of the /home/novels index: a heading, its cover, its Read link."""
        main = self._main(soup)
        catalog: List[Dict[str, Any]] = []
        seen: Set[str] = set()
        title = ""
        cover: Optional[str] = None
        pending_cover: Optional[str] = None
        for el in main.find_all(["h2", "img", "a"]):
            if el.name == "img":
                pending_cover = image_url(self, el)
            elif el.name == "h2":
                title = _clean_text(el)
                cover = pending_cover
                pending_cover = None
            elif title and _clean_text(el) == "Read":
                url = self.absolute_url(str(el.get("href") or ""))
                if url and url not in seen:
                    seen.add(url)
                    catalog.append({"title": title, "url": url, "cover": cover})
        return catalog

    @staticmethod
    def _candidate_pages(soup: PageSoup) -> List[Tuple[str, str]]:
        """(slug, title) novel-page candidates from the pagesMap inventory
        in the page's wix-viewer-model: static pages (a pageJsonFileName)
        other than the index itself, chapter pages and furniture pages."""
        script = soup.select_one("script#wix-viewer-model")
        try:
            data = json.loads(script.get_text() if script is not None else "")
        except ValueError as e:
            raise LNException(f"No wix-viewer-model inventory at {_NOVELS_URL}") from e
        router: Any = {}
        if isinstance(data, dict):
            configs = data.get("siteFeaturesConfigs")
            if isinstance(configs, dict):
                router = configs.get("router") or {}
        pages_map: Any = router.get("pagesMap") if isinstance(router, dict) else None
        if not isinstance(pages_map, dict):
            raise LNException(f"No pagesMap inventory at {_NOVELS_URL}")
        index_slug = _NOVELS_URL.rsplit("/", 1)[-1]
        candidates: List[Tuple[str, str]] = []
        for entry in pages_map.values():
            if not isinstance(entry, dict) or not entry.get("pageJsonFileName"):
                continue
            slug = entry.get("pageUriSEO")
            if not isinstance(slug, str) or not slug or "/" in slug:
                continue
            if slug == index_slug or _CHAPTER_SLUG_RE.search(slug) or _UTILITY_SLUG_RE.match(slug):
                continue
            title = entry.get("title")
            candidates.append((slug, title if isinstance(title, str) else ""))
        return candidates

    def _page_record(self, soup: PageSoup, url: str, fallback_title: str) -> Dict[str, Any]:
        main = self._main(soup)
        title = ""
        title_el = soup.select_one("title")
        if title_el:
            title = _clean_text(title_el).split(" | ")[0].strip()
        if not title:
            rich_texts = self._rich_texts(main)
            title = _clean_text(rich_texts[0]) if rich_texts else fallback_title
        img = main.select_one("img[src]")
        return {"title": title, "url": url, "cover": image_url(self, img)}

    def _build_catalog(self) -> List[Dict[str, Any]]:
        """Listed novels union the inventoried pages carrying a Releases block.

        Candidate fetches are sequential and uncaught: a 403 or challenge
        fails the whole build rather than silently returning a partial
        catalog.
        """
        soup = self.scraper.get_soup(_NOVELS_URL)
        self._raise_if_challenge(soup)
        listed = self._listed_novels(soup)
        if not listed:
            raise LNException(f"Novels index lists no novels at {_NOVELS_URL}")
        records: Dict[str, Dict[str, Any]] = {r["url"]: r for r in listed}
        candidates = self._candidate_pages(soup)
        for slug, fallback_title in candidates:
            url = self.absolute_url(f"{_HOME}/{slug}")
            page = self.scraper.get_soup(url)
            self._raise_if_challenge(page)
            if not self._release_links(self._main(page)):
                continue
            if url not in records:
                records[url] = self._page_record(page, url, fallback_title)
        catalog = list(records.values())
        if len(catalog) < _MIN_NOVELS:
            raise LNException(
                f"Catalog holds only {len(catalog)} novels; refusing a partial catalog"
            )
        logger.info(
            "Catalog: %d novels (%d listed, %d candidate pages scanned)",
            len(catalog),
            len(listed),
            len(candidates),
        )
        return catalog

    def _catalog(self) -> List[Dict[str, Any]]:
        if self._catalog_data is None:
            self._catalog_data = self._build_catalog()
        return self._catalog_data

    @staticmethod
    def _record(rec: Dict[str, Any]) -> SearchResult:
        return SearchResult(title=rec["title"], url=rec["url"], cover=str(rec.get("cover") or ""))

    def search(self, query: str) -> List[SearchResult]:
        # The site has no search; filter the catalog locally.
        terms = [t for t in query.lower().split() if t]
        if not terms:
            return []
        return [
            self._record(r) for r in self._catalog() if all(t in r["title"].lower() for t in terms)
        ][:50]

    # -- novel --------------------------------------------------------- #

    def read_novel(self, novel: Novel) -> None:
        soup = self.scraper.get_soup(novel.url)
        main = self._main(soup)
        rich_texts = self._rich_texts(main)

        title = ""
        title_el = soup.select_one("title")
        if title_el:
            title = _clean_text(title_el).split(" | ")[0].strip()
        if not title and rich_texts:
            title = _clean_text(rich_texts[0])
        novel.title = title

        img = main.select_one("img[src]")
        novel.cover_url = image_url(self, img, page_url=novel.url) or ""

        # Synopsis blocks sit between the title block and the "Releases:" block.
        synopsis: List[str] = []
        for block in rich_texts[1:]:
            text = _clean_text(block)
            if text.startswith("Releases"):
                break
            paras = [_clean_text(p) for p in block.find_all("p")]
            paras = [t for t in paras if t]
            synopsis.extend(paras or ([text] if text else []))
        novel.synopsis = "\n\n".join(synopsis)

        # Chapter links follow the "Releases:" block, in reading order.
        links = self._release_links(main)
        if not links:
            raise LNException(f"No releases listed at {novel.url}")
        for link_title, url in links:
            novel.add_chapter(
                id=len(novel.chapters) + 1,
                url=url,
                title=link_title,
                volume=1,
            )

    # -- chapter ------------------------------------------------------- #

    @staticmethod
    def _strip_body_chrome(body: PageSoup) -> None:
        """Drop empty paragraphs and the trailing site-boilerplate block.

        Backward scan from the last paragraph. A trailer paragraph is
        dropped; a short (< _TRAILER_SHORT_CHARS chars) non-TL/N paragraph
        is dropped only once a further trailer paragraph sits before it,
        i.e. it lies between two trailer paragraphs (the picture caption
        between the Discord promo and the sign-off). The scan stops at the
        first long story paragraph, and at a TL/N paragraph, which is
        always kept -- except that a trailer paragraph immediately before
        that TL/N (the bare ****** separator of the same sign-off block)
        is still dropped when a trailer was already dropped after the
        TL/N. Short story paragraphs just before the trailer block, and
        mid-story ****** breaks, are kept. Media blocks (the wow-image
        figure a promo paragraph introduces) inside the dropped zone go
        with it.
        """
        for p in list(body.find_all("p")):
            if not _clean_text(p):
                p.decompose()
        paras = [p for p in body.find_all("p") if _clean_text(p)]
        if len(paras) < 2:
            return
        texts = [_clean_text(p) for p in paras]
        dropped: Set[int] = set()
        pending: List[int] = []
        seen_trailer = False
        after_tl = False
        for i in range(len(texts) - 1, -1, -1):
            text = texts[i]
            is_trailer = _TRAILER_RE.search(text) is not None
            if after_tl:
                if is_trailer and seen_trailer:
                    dropped.add(i)
                break
            if is_trailer:
                if pending and not seen_trailer:
                    break
                dropped.add(i)
                dropped.update(pending)
                pending.clear()
                seen_trailer = True
                continue
            if text.startswith("TL/N"):
                pending.clear()
                after_tl = True
                continue
            if len(text) >= _TRAILER_SHORT_CHARS:
                break
            pending.append(i)
            if len(pending) > _TRAILER_GAP_MAX:
                break
        if not dropped:
            return
        dropped_paras = [paras[i] for i in sorted(dropped)]
        dropped_ids = {id(p.tag) for p in dropped_paras}
        descendants = body.find_all(True)
        pos = {id(el.tag): idx for idx, el in enumerate(descendants)}
        first_pos = pos[id(dropped_paras[0].tag)]
        media: List[PageSoup] = []
        seen_media: Set[int] = set()
        for el in descendants:
            if el.name != "img" or pos[id(el.tag)] < first_pos:
                continue
            if any(a.name == "p" and id(a.tag) not in dropped_ids for a in el.parents()):
                continue
            target: PageSoup = el
            for anc in el.parents():
                if anc.tag is body.tag:
                    break
                if anc.name == "wow-image":
                    target = anc
                elif anc.name == "figure":
                    target = anc
                    break
            if target.select("p") or id(target.tag) in seen_media:
                continue
            seen_media.add(id(target.tag))
            media.append(target)
        for el in media:
            el.decompose()
        for p in dropped_paras:
            p.decompose()

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(chapter.url)
        # Blog-post chapters: the post's own description (sidebar excerpts share the hook).
        body = soup.select_one("[data-hook='post'] [data-hook='post-description']")
        if not body:
            descriptions = soup.select("[data-hook='post-description']")
            if descriptions:
                body = max(descriptions, key=lambda el: len(_clean_text(el)))
        if not body:
            # Static chapter pages: the large rich-text block after the title block.
            rich_texts = self._rich_texts(self._main(soup))
            candidates = rich_texts[1:] if len(rich_texts) > 1 else rich_texts
            body = max(candidates, key=lambda el: len(_clean_text(el)), default=PageSoup())
        if not body:
            raise LNException(f"No chapter body at {chapter.url}")
        self._strip_body_chrome(body)
        if len(_clean_text(body).split()) < 10:
            raise LNException(f"Locked or empty chapter: {chapter.url}")
        chapter.body = self.cleaner.extract_contents(body)
