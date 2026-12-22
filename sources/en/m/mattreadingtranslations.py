"""mattreadingtranslations.com (MattReading) - English translations, self-hosted WordPress.

One WordPress category per novel; its posts are the chapters. The category
name is a short label ("Merchant"), so the novel's title is taken from the
"<Title> - Chapter N" prefix of its posts and matched to the novel list on
/novels/, which also gives the status, cover and synopsis.

Patreon early-access chapters ("Unlock with Patreon") are skipped and counted
in the log. Patreon-only content off the site is not read. The Patreon,
Discord and ad-free promo lines are removed from the body.
"""

from html import unescape
import re
from typing import Any, Dict, Optional, Tuple

from lncrawl.core import Chapter, Novel, NovelStatus, PageSoup
from lncrawl.templates.wpcategory import WpCategoryTemplate

#: "<Novel> - Chapter N": the novel name before the separator
_NAME_RE = re.compile(r"^(.+?)\s+[–—-]\s+(?=Chapter\b)")
#: a novel-list entry: "<Title> (Complete|Ongoing|Hiatus|Dropped)"
_LIST_RE = re.compile(r"^(.+?)\s*\((Complete|Ongoing|Hiatus|Dropped)\)$")
_STATUS = {
    "complete": NovelStatus.completed,
    "ongoing": NovelStatus.ongoing,
    "hiatus": NovelStatus.hiatus,
    "dropped": NovelStatus.cancelled,
}
#: promo lines the site adds to its bodies
_PROMO_PATTERNS = [
    r"patreon\.com",
    r"discord\.gg",
    r"Join my Discord",
    r"support me on Patreon",
    r"Tired of (?:seeing )?Ads",
    r"Any tier of subscription",
]
_PROMO_RE = re.compile("|".join(_PROMO_PATTERNS), re.IGNORECASE)


def _key(text: str) -> str:
    """Comparable form of a title: lowercase letters and digits only."""
    return re.sub(r"[^a-z0-9]", "", unescape(text).lower())


class MattReadingCrawler(WpCategoryTemplate):
    base_url = ["https://mattreadingtranslations.com/"]
    language = "en"
    has_mtl = False
    excluded_categories = WpCategoryTemplate.excluded_categories | {"novels"}
    #: Patreon early-access posts show this wall in their body
    locked_body_re = re.compile(
        r"To view this content, you must be a member of|Unlock with Patreon",
        re.IGNORECASE,
    )

    category_search = True
    skip_locked_posts = True
    body_from_rest = True

    def initialize(self) -> None:
        super().initialize()
        self._novel_soup: PageSoup = PageSoup()
        for pattern in _PROMO_PATTERNS:
            self.cleaner.bad_text_regex.add(pattern)

    def parse_extra_metadata(self, soup: PageSoup, novel: Novel) -> None:
        self._novel_soup = soup

    def read_novel(self, novel: Novel) -> None:
        super().read_novel(novel)
        self.parse_novel_extras(self._category, self._novel_soup, novel)

    def parse_chapter_body(self, soup: PageSoup, chapter: Chapter) -> None:
        if not soup:
            return
        # the post repeats its chapter heading as the first paragraph
        paras = [p for p in soup.find_all("p") if p.get_text(strip=True)]
        if paras and re.match(
            re.escape(chapter.title or "") + r"\b",
            paras[0].get_text(" ", strip=True),
            re.IGNORECASE,
        ):
            paras[0].decompose()
        # trailing Patreon / Discord promo paragraphs; translator notes above them stay
        for p in reversed([p for p in soup.find_all("p") if p.get_text(strip=True)]):
            if not _PROMO_RE.search(p.get_text(" ", strip=True)):
                break
            p.decompose()
        super().parse_chapter_body(soup, chapter)

    def parse_novel_extras(self, cat: Dict[str, Any], soup: PageSoup, novel: Novel) -> None:
        """Title, status, cover and synopsis; chapter titles lose the novel name."""
        name = None
        for ch in novel.chapters:
            m = _NAME_RE.search(ch.title or "")
            if m:
                name = (m.group(1) or "").replace("\ufeff", "").strip()
                break
        for ch in novel.chapters:
            ch.title = _NAME_RE.sub("", ch.title or "")
        if not name:
            return
        novel.title = name
        entry = self._list_entry(name)
        if not entry:
            return
        url, status = entry
        page = self.scraper.get_soup(url)
        body = page.select_one(".entry-content")
        if not body:
            return
        novel.status = _STATUS.get(status.lower(), NovelStatus.unknown).value
        img = next(
            (i for i in body.find_all("img") if "/wp-content/uploads/" in (i.get("src") or "")),
            None,
        )
        if img is not None:
            novel.cover_url = self.image_url(img)
        paras = [p.get_text(" ", strip=True) for p in body.find_all("p")]
        paras = [t for t in paras if t and not _PROMO_RE.search(t)]
        if paras:
            novel.synopsis = "\n".join(paras)

    def _list_entry(self, name: str) -> Optional[Tuple[Any, ...]]:
        """(novel page URL, status word) of the /novels/ entry titled ``name``."""
        wanted = _key(name)
        for a in self.scraper.get_soup(f"{self.home_url}novels/").select("a[href]"):
            m = _LIST_RE.match(a.get_text(" ", strip=True))
            if m and _key(m.group(1) or "") == wanted:
                return a["href"], m.group(2)
        return None
