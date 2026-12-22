"""Velicres Realm (velicresrealm.com). English, WordPress with custom novel/chapter types.

- Catalog: REST ``novel`` (one page of 100 covers the whole site).
- Metadata: REST ``novel/<id>`` ``meta_box`` (original author, translator id, status,
  cover, arc ranges) plus ``genre`` names and the blurb in ``content``.
- Chapter list: the novel page index (``.kv-novel-index-v5``). The REST chapter filter
  by novel is ignored by the server, so the page index is the only per-novel list.
  The page has no pagination; it is complete (checked against REST totals).
- Body: REST ``chapter?slug=`` ``content.rendered``. Trailing promo lines
  ("Christmas Celebration is live ...") are removed.
- Chapters are not locked on this site (none were gated in sampling).
- Arc ranges from ``novel_arcs`` become the volumes.
"""

from __future__ import annotations

from html import unescape
import logging
import re
from typing import Any, cast
from urllib.parse import quote, quote_plus, unquote, urlparse

from bs4 import BeautifulSoup

from lncrawl.core import (
    Chapter,
    CrawlerTemplate,
    Novel,
    SearchResult,
    Volume,
    parse_status,
)
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)
_HOME = "https://velicresrealm.com/"
_API = f"{_HOME}wp-json/wp/v2/"
_LIST_FIELDS = "id,link,title,meta_box"
_NOVEL_FIELDS = "id,link,title,meta_box,genre,content"
_UPLOADS = "https://velicresrealm.com/wp-content/uploads/"
_PROMO = re.compile(r"(?i)celebration is live|unlock more chapter")
# In-story reader comments pasted into the blurb ("Reader A: ...").
_READER_COMMENT = re.compile(r"^Reader [A-Z]\s*[:：]")
# Generic author-image placeholder: the REST meta points at it but the novel page never shows it.
_PLACEHOLDER_COVER = re.compile(r"authorimagespace", re.IGNORECASE)
_NUM = re.compile(r"(?i)^ch(?:apter)?\s*([\d.]+)")


def _make_soup(html: str) -> BeautifulSoup:
    return BeautifulSoup(html or "", "lxml")


class VelicresRealmCrawler(CrawlerTemplate):
    base_url = ["https://velicresrealm.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    def initialize(self) -> None:
        self._genres: dict[str, Any] | None = None
        self._translators: dict[str, Any] = {}

    def _soup(self, url: str, **kwargs: object) -> BeautifulSoup:
        return BeautifulSoup(self.scraper.get(url, **kwargs).content, "lxml")

    # -- helpers ------------------------------------------------------- #

    def _cover(self, n: dict[str, Any]) -> str | None:
        covers = (n.get("meta_box") or {}).get("novel_cover") or []
        if covers and covers[0].get("file") and not _PLACEHOLDER_COVER.search(covers[0]["file"]):
            return cast(str | None, _UPLOADS + covers[0]["file"])
        return None

    def _result(self, n: dict[str, Any]) -> SearchResult:
        mb = n.get("meta_box") or {}
        return SearchResult(
            title=unescape(n["title"]["rendered"]).strip(),
            url=n["link"],
            info=(mb.get("status") or "").strip(),
            cover=self._cover(n),
        )

    def _genre_names(self) -> dict[str, Any]:
        if self._genres is None:
            data = self.scraper.get_json(f"{_API}genre?per_page=100&_fields=id,name") or []
            self._genres = {g["id"]: unescape(g["name"]).strip() for g in data}
        return self._genres

    def _translator(self, tid: Any) -> str:
        if not tid:
            return ""
        if tid not in self._translators:
            data = self.scraper.get_json(f"{_API}translator/{tid}?_fields=id,title") or {}
            name = (data.get("title") or {}).get("rendered") or ""
            self._translators[tid] = unescape(name).strip()
        return cast(str, self._translators[tid])

    def _blurb(self, n: dict[str, Any]) -> str:
        html = (n.get("content") or {}).get("rendered") or ""
        soup = _make_soup(html)
        paras = [" ".join(p.stripped_strings) for p in soup.find_all("p")]
        paras = [x for x in paras if x]
        if not paras:
            paras = list(soup.stripped_strings)
        return "\n\n".join(x for x in paras if not _READER_COMMENT.match(x))

    @staticmethod
    def _arcs(mb: dict[str, Any]) -> list[Any]:
        arcs: list[Any] = []
        for line in (mb.get("novel_arcs") or "").splitlines():
            parts = [x.strip() for x in line.split("|")]
            # "Name|start|end"; some rows are "Name 68|82", where the start is
            # the trailing number of the name.
            if len(parts) == 2 and parts[0]:
                start_m = re.search(r"(\d+)$", parts[0])
                if start_m:
                    parts = [parts[0], start_m.group(1), parts[1]]
            if len(parts) != 3 or not parts[0]:
                continue
            try:
                start, end = float(parts[1]), float(parts[2])
            except ValueError:
                continue
            arcs.append((parts[0], start, end))
        return arcs

    # -- search --------------------------------------------------------- #

    def search(self, query: str) -> list[SearchResult]:
        data = (
            self.scraper.get_json(
                f"{_API}novel?search={quote_plus(query)}&per_page=50&_fields={_LIST_FIELDS}"
            )
            or []
        )
        return [self._result(n) for n in data]

    # -- novel --------------------------------------------------------- #

    def read_novel(self, novel: Novel) -> None:
        self.novel_url = novel.url
        soup = self._soup(novel.url)
        body = soup.find("body")
        m = re.search(r"postid-(\d+)", " ".join(body.get("class") or [] if body else []))
        if not m:
            raise LNException(f"Novel id not found on {novel.url}")
        n = self.scraper.get_json(f"{_API}novel/{m.group(1)}?_fields={_NOVEL_FIELDS}") or {}
        mb = n.get("meta_box") or {}

        novel.title = unescape((n.get("title") or {}).get("rendered") or "").strip()
        novel.language = self.language
        novel.author = unescape(mb.get("original_author") or "").strip()
        novel.cover_url = self._cover(n) or ""
        novel.synopsis = self._blurb(n)

        genres = self._genre_names()
        tags = [genres[g] for g in n.get("genre", []) if g in genres]
        novel.tags = tags
        novel.is_adult = any(t.lower() == "adult" for t in tags)

        original = unescape(mb.get("original_title") or "").strip()
        if original and original != novel.title:
            novel.alternative_titles = [original]

        translator = self._translator(mb.get("translator"))
        if translator:
            novel.translators = [translator]

        novel.status = parse_status((mb.get("status") or "").strip().lower()) or "Unknown"

        # Chapter list: the novel page index, in page order.
        rows: list[Any] = []
        for a in soup.select(".kv-novel-index-v5 a.kv-index-chapter[href]"):
            label_el = a.select_one(".kv-index-number")
            label = label_el.get_text(strip=True) if label_el else ""
            num_m = _NUM.match(label)
            num = float(num_m.group(1)) if num_m else None
            num_text = num_m.group(1) if num_m else label
            title_el = a.select_one(".kv-index-title")
            title = title_el.get_text(" ", strip=True) if title_el else ""
            rows.append((self.absolute_url(a["href"]), num, num_text, title))
        if not rows:
            raise LNException(f"No chapters in the index of {novel.url}")

        arcs = self._arcs(mb)
        seen = set()
        last_vol = None
        for url, num, num_text, title in rows:
            if url in seen:
                continue
            seen.add(url)
            vol = None
            if num is not None:
                for i, (_, start, end) in enumerate(arcs):
                    if start <= num <= end:
                        vol = i + 1
                        break
            if vol is None:
                vol = last_vol or 1
            last_vol = vol

            if num_text:
                name = f"Chapter {num_text}"
                full = f"{name} – {title}" if title else name
            else:
                full = title
            novel.chapters.append(
                Chapter(
                    id=len(novel.chapters) + 1,
                    url=url,
                    title=full,
                    volume=vol,
                )
            )

        if arcs:
            novel.volumes = [Volume(id=i + 1, title=name) for i, (name, _, _) in enumerate(arcs)]
        else:
            novel.volumes = [Volume(id=1)]

    # -- body ---------------------------------------------------------- #

    @staticmethod
    def _strip_promo(soup: BeautifulSoup) -> None:
        for p in reversed(soup.find_all("p")):
            text = p.get_text(" ", strip=True)
            if text and not _PROMO.search(text):
                break
            p.decompose()

    def download_chapter(self, chapter: Chapter) -> None:
        slug = unquote(urlparse(chapter.url).path.rstrip("/").split("/")[-1])
        data = (
            self.scraper.get_json(f"{_API}chapter?slug={quote(slug)}&_fields=content.rendered")
            or []
        )
        if not data:
            raise LNException(f"Chapter not found via REST: {chapter.url}")
        soup = _make_soup(data[0]["content"]["rendered"])
        self._strip_promo(soup)
        chapter.body = self.cleaner.extract_contents(soup.body or soup)
