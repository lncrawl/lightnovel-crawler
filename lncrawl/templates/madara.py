import logging
import re
from typing import Dict, Iterable, List, Optional, Tuple
from urllib.parse import urlencode

from ..core import Chapter, Novel, NovelStatus, PageSoup, SearchResult, SoupTemplate, Volume
from ..core.models import parse_status as to_status
from ..exceptions import LNException

logger = logging.getLogger(__name__)

_STATUS = {
    "ongoing": NovelStatus.ongoing.value,
    "on going": NovelStatus.ongoing.value,
    "completed": NovelStatus.completed.value,
    "complete": NovelStatus.completed.value,
    "end": NovelStatus.completed.value,
    "hiatus": NovelStatus.hiatus.value,
    "on hold": NovelStatus.hiatus.value,
    "dropped": NovelStatus.cancelled.value,
    "canceled": NovelStatus.cancelled.value,
}
_EMPTY = {"", "updating", "n/a", "na", "-", "unknown", "none"}
_LOCK_RE = re.compile(r"(^|\s)(premium|premium-block|vip|locked)(\s|$)|coin", re.IGNORECASE)
_PLACEHOLDER_RE = re.compile(
    r"dflazy|(^|/)lazy[-.\w]*\.(png|jpe?g|gif|svg)|^data:|placeholder|no-?image",
    re.IGNORECASE,
)
_NUM_RE = re.compile(r"(\d+(?:\.\d+)?)")
_ADULT_TERMS = {"adult", "mature", "smut", "r18", "r-18", "r19"}


class MadaraTemplate(SoupTemplate):
    is_template = True

    search_item_list_selector = ".c-tabs-item__content"
    search_item_title_selector = ".post-title h3 a, .post-title a"
    search_item_url_selector = ".post-title h3 a, .post-title a"

    novel_title_selector = ".post-title h1"
    novel_cover_selector = ".summary_image a img"
    novel_author_selector = '.author-content a[href*="manga-author"]'
    novel_tags_selector = '.genres-content a[rel="tag"]'
    novel_genres_selector = '.genres-content a[rel="tag"]'
    novel_synopsis_selector = ".description-summary a"

    chapter_list_selector = "ul.main .wp-manga-chapter a"
    chapter_body_selector = "div.reading-content"

    def initialize(self) -> None:
        self.cleaner.bad_tags.update(["h3"])
        self.cleaner.bad_css.update(['a[href="javascript:void(0)"]'])

    def build_search_url(self, query: str):
        params = dict(
            s=query,
            post_type="wp-manga",
            op="",
            author="",
            artist="",
            release="",
            adult="",
        )
        return f"{self.scraper.origin}?{urlencode(params)}"

    def parse_search_item_info(self, soup: PageSoup) -> str:
        latest = soup.select_one(".latest-chap .chapter a")
        votes = soup.select_one(".rating .total_votes")
        return "%s | Rating: %s" % (latest.text, votes.text)

    def parse_title(self, soup: PageSoup, novel: Novel) -> None:
        tag = soup.select_one(self.novel_title_selector)
        tag.decompose("span")
        novel.title = tag.text

    def image_url(self, tag: PageSoup) -> str:
        if not tag:
            return ""
        for attr in ("data-src", "data-lazy-src", "src", "content"):
            url = tag.get(attr)
            if url:
                return self.absolute_url(url)
        return ""

    def _content_items(self, soup: PageSoup) -> Dict[str, PageSoup]:
        items: Dict[str, PageSoup] = {}
        for item in soup.select(".post-content_item, .post-content .post-status .summary-content"):
            head = item.select_one(".summary-heading")
            content = item.select_one(".summary-content")
            if not head or not content:
                continue
            key = head.get_text(" ", strip=True).rstrip(":").strip().lower()
            items.setdefault(key, content)
        return items

    @staticmethod
    def _values(tag: PageSoup) -> List[str]:
        if not tag:
            return []
        links = tag.select("a")
        vals = (
            [a.get_text(" ", strip=True) for a in links]
            if links
            else re.split(r"\s*[,;/]\s*", tag.get_text(" ", strip=True))
        )
        return [v for v in dict.fromkeys(vals) if v and v.lower() not in _EMPTY]

    def _field_values(self, items: Dict[str, PageSoup], *names: str) -> List[str]:
        for key, tag in items.items():
            if any(key.startswith(name) for name in names):
                return self._values(tag)
        return []

    def parse_status(self, soup: PageSoup, novel: Novel) -> None:
        status = self._field_values(self._content_items(soup), "status")
        if not status:
            return
        word = status[0].strip().lower()
        value = _STATUS.get(word) or to_status(word)
        if value:
            novel.status = value

    def parse_alternative_titles(self, soup: PageSoup, novel: Novel) -> None:
        alts = self._field_values(self._content_items(soup), "alternative")
        if alts:
            novel.alternative_titles = alts

    def parse_genres(self, soup: PageSoup, novel: Novel) -> None:
        genres = self._field_values(self._content_items(soup), "genre")
        if self.novel_genres_selector:
            genres += [t.text for t in soup.select(self.novel_genres_selector) if t.text]
        novel.genres = list(dict.fromkeys(genres))

    def select_chapter_tags(
        self,
        tag: PageSoup,
        novel: Novel,
        volume: Optional[Volume] = None,
    ) -> Iterable[PageSoup]:
        try:
            clean_novel_url = novel.url.split("?")[0].strip("/")
            response = self.scraper.submit_form(f"{clean_novel_url}/ajax/chapters/")
            tag = self.scraper.make_soup(response)
            chapters = tag.select(self.chapter_list_selector)
            return reversed(list(chapters))
        except Exception:
            logger.debug("Failed to fetch chapters using ajax", exc_info=True)

        nl_id = tag.select_one("#manga-chapters-holder[data-id]")
        if not nl_id:
            raise LNException("No chapter id tag found for alternate method")

        try:
            response = self.scraper.submit_form(
                f"{self.scraper.origin}wp-admin/admin-ajax.php",
                data={
                    "action": "manga_get_chapters",
                    "manga": nl_id["data-id"],
                },
            )
            tag = self.scraper.make_soup(response)
            chapters = tag.select(self.chapter_list_selector)
            return reversed(list(chapters))
        except Exception as e:
            raise LNException("Failed to fetch chapters using alternate method") from e


class MadaraTLTemplate(MadaraTemplate):
    """Translation-group flavour: per-novel info rows, locked chapters and volume groups."""

    is_template = True
    can_search = True
    request_rate_limit = 1

    locked_body_re = re.compile(
        r"This chapter is locked|Buy it\?|unlock this chapter", re.IGNORECASE
    )

    def read_novel(self, novel: Novel) -> None:
        self.novel_url = novel.url
        super().read_novel(novel)

    def parse_cover(self, soup: PageSoup, novel: Novel) -> None:
        tag = soup.select_one(".summary_image img")
        url = self.image_url(tag)
        if not url or _PLACEHOLDER_RE.search(url):
            og = soup.select_one('meta[property="og:image"]')
            content = og.get("content") if og else ""
            url = self.absolute_url(content) if content else ""
        novel.cover_url = "" if (not url or _PLACEHOLDER_RE.search(url)) else url

    def parse_authors(self, soup: PageSoup, novel: Novel) -> None:
        authors = self._field_values(self._content_items(soup), "author")
        if authors:
            novel.author = ", ".join(authors)
        else:
            super().parse_authors(soup, novel)

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        tag = soup.select_one(
            ".description-summary .summary__content, .description-summary, .manga-excerpt"
        )
        if not tag:
            novel.synopsis = ""
            return
        for bad in tag.select(".c-content-readmore, .content-readmore, script, style"):
            bad.decompose()
        novel.synopsis = self.cleaner.extract_contents(tag)

    def parse_alternative_titles(self, soup: PageSoup, novel: Novel) -> None:
        alts = self._field_values(self._content_items(soup), "alternative")
        if alts:
            novel.alternative_titles = alts

    def parse_tags(self, soup: PageSoup, novel: Novel) -> None:
        tags = self._field_values(self._content_items(soup), "tag")
        tags += [a.get_text(" ", strip=True) for a in soup.select(".tags-content a")]
        novel.tags = [t for t in dict.fromkeys(tags) if t]

    def parse_genres(self, soup: PageSoup, novel: Novel) -> None:
        genres = self._field_values(self._content_items(soup), "genre")
        genres += [a.get_text(" ", strip=True) for a in soup.select(".genres-content a")]
        novel.genres = [t for t in dict.fromkeys(genres) if t]

    def parse_translators(self, soup: PageSoup, novel: Novel) -> None:
        teams = self._field_values(self._content_items(soup), "team", "translator", "translation")
        if teams:
            novel.translators = teams

    def parse_status(self, soup: PageSoup, novel: Novel) -> None:
        status = self._field_values(self._content_items(soup), "status")
        if not status:
            return
        word = status[0].strip().lower()
        value = _STATUS.get(word) or to_status(word)
        if value:
            novel.status = value

    def parse_extra_metadata(self, soup: PageSoup, novel: Novel) -> None:
        if soup.select_one(".manga-title-badges.adult") or any(
            t.lower() in _ADULT_TERMS for t in (*novel.genres, *novel.tags)
        ):
            novel.is_adult = True

    def parse_search_item(self, soup: PageSoup) -> SearchResult:
        link = soup.select_one(".post-title h3 a, .post-title h2 a, .post-title a")
        title = link.text.strip() if link else self.parse_search_item_title(soup)
        url = self.absolute_url(link.get("href")) if link else ""
        latest = soup.select_one(".latest-chap .chapter a")
        info = latest.text.strip() if latest else ""
        cover = self.image_url(soup.select_one(".tab-thumb img, img"))
        return SearchResult(title=title, url=url, info=info, cover=cover)

    def fetch_chapter_list_soup(self, soup: PageSoup) -> PageSoup:
        clean = self.novel_url.split("?")[0].rstrip("/")
        try:
            res = self.scraper.submit_form(f"{clean}/ajax/chapters/")
            ajax = self.scraper.make_soup(res)
            if ajax.select_one("li.wp-manga-chapter"):
                return ajax
        except Exception as e:
            logger.debug("ajax/chapters failed: %s", e)
        holder = soup.select_one("#manga-chapters-holder[data-id]")
        if holder:
            res = self.scraper.submit_form(
                f"{self.scraper.origin}wp-admin/admin-ajax.php",
                data={"action": "manga_get_chapters", "manga": holder["data-id"]},
            )
            return self.scraper.make_soup(res)
        return soup

    def is_locked_row(self, li: PageSoup, marks_free: bool) -> bool:
        classes = li.get("class")
        if marks_free:
            return "free-chap" not in classes
        return bool(_LOCK_RE.search(classes) or li.select_one(".fa-lock, .icon-lock"))

    def parse_toc(self, soup: PageSoup, novel: Novel) -> None:
        self.parse_madara_chapters(soup, novel)

    def parse_madara_chapters(self, soup: PageSoup, novel: Novel) -> None:
        lst = self.fetch_chapter_list_soup(soup)
        rows = lst.select("li.wp-manga-chapter")
        marks_free = any("free-chap" in li.get("class") for li in rows)
        entries: List[Tuple[str, PageSoup]] = []
        locked = 0
        for li in rows:
            a = li.select_one("a[href]")
            if not a:
                continue
            if self.is_locked_row(li, marks_free):
                locked += 1
                continue
            parent = li.closest("li.parent")
            vol = ""
            if parent:
                head = parent.find("a", recursive=False)
                vol = head.get_text(" ", strip=True) if head else ""
            entries.append((vol, a))
        if self.list_is_newest_first(entries):
            entries.reverse()

        vol_ids: Dict[str, int] = {}
        seen = set()
        for vol, a in entries:
            url = self.absolute_url(a.get("href"))
            if url in seen:
                continue
            seen.add(url)
            if vol not in vol_ids:
                vol_id = len(vol_ids) + 1
                vol_ids[vol] = vol_id
                novel.add_volume(id=vol_id, title=vol)
            for span in a.select("span, i"):
                span.extract()
            novel.add_chapter(
                id=len(novel.chapters) + 1,
                title=a.get_text(" ", strip=True),
                url=url,
                volume=vol_ids[vol],
            )
        if locked:
            logger.info("Skipped %d locked chapter(s) of %s", locked, self.novel_url)

    @staticmethod
    def list_is_newest_first(entries: Iterable[Tuple[str, PageSoup]]) -> bool:
        def num(a: PageSoup) -> Optional[float]:
            match = _NUM_RE.search(a.get_text(" ", strip=True))
            return float(match.group(1)) if match else None

        nums = [n for n in (num(a) for _, a in entries) if n is not None]
        if len(nums) >= 2 and nums[0] != nums[-1]:
            return nums[0] > nums[-1]
        return True

    def parse_chapter_body(self, soup: PageSoup, chapter: Chapter) -> None:
        text = soup.get_text(" ", strip=True)
        if self.locked_body_re.search(text[:500]) and len(soup.get_text(strip=True)) < 1500:
            raise LNException(f"Locked chapter: {chapter.url}")
        super().parse_chapter_body(soup, chapter)
