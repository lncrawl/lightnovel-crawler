"""mixer3007.wordpress.com - English translations of web novels.

WordPress.com blog. Each novel is a post category and its chapters are the posts
in that category (``WpCategoryTemplate``). WordPress.com does not serve
``/wp-json`` on the blog host, so the REST calls go to the public WordPress.com
API for the site.

The category name is the novel title. The novel page ``/<slug>/`` (same slug as the
category; WordPress may redirect to a longer slug) is tried for the author (the
"<title> by <author>" heading) and the og:image cover. Not every novel has one: on a live check 6 of 19 novel pages returned 404.
Those categories keep empty author and cover. The site states no status.

Body: the REST ``content.rendered``. Protected or "Protected:"/"Private:" posts
are skipped and counted by the template.
"""

import logging
import re
from typing import Any, Dict, List
import unicodedata

from lncrawl.core import Novel, PageSoup
from lncrawl.core.models import NovelStatus
from lncrawl.templates.wpcategory import WpCategoryTemplate

logger = logging.getLogger(__name__)

# A repost suffix: a digit, a dash, then a single digit 2-9 at the end of the slug ("novel-3-2" is a repost of "novel-3").
# A suffix with no digit before it ("novel-2") is part of a title, so it is not a repost.
# Two-digit numbers ("volume-2-12") are chapter numbers, not reposts.
_REPOST_RE = re.compile(r"(\d)-([2-9])$")
# Byline at the end of a heading: "<title> by <author>" (the title may be quoted).
_BYLINE_RE = re.compile(r"\sby\s+([^“”\"~]{2,60})$")


def _clean_url(url: str) -> str:
    return (url or "").split("?")[0].split("#")[0].rstrip("/")


def _norm_title(title: str) -> str:
    """Title form used to compare a repost with its stem: Unicode NFKC, curly quotes and
    dashes folded to ASCII, whitespace collapsed, case ignored."""
    t = unicodedata.normalize("NFKC", title or "")
    t = re.sub(r"[‘’‛`´]", "'", t)
    t = re.sub(r"[“”„]", '"', t)
    t = re.sub(r"[‐‑‒–—−]", "-", t)
    return re.sub(r"\s+", " ", t).strip().casefold()


def _is_past_last_page(error: Exception) -> bool:
    """True for WordPress' answer to a page past the last one (400 rest_post_invalid_page_number)."""
    response = getattr(error, "response", None)
    if response is None or getattr(response, "status_code", None) != 400:
        return False
    try:
        return bool(response.json().get("code") == "rest_post_invalid_page_number")
    except (AttributeError, ValueError):
        return False


def _drop_reposts(chapters: List[Any]) -> List[Any]:
    """Drop exact duplicate URLs and true reposts.

    A post at ``<stem>-N`` (N = 2-9, after a digit) is a repost only when the post at ``<stem>``
    exists and both titles are equal after ``_norm_title`` and are not empty. Anything else,
    including a ``-2`` that is a Part 2 with its own title, is kept as its own chapter.
    """
    first: Dict[str, Any] = {}
    for ch in chapters:
        first.setdefault(_clean_url(ch.url), ch)

    seen = set()
    kept: List[Any] = []
    for ch in chapters:
        url = _clean_url(ch.url)
        if url in seen:
            continue
        seen.add(url)
        m = _REPOST_RE.search(url)
        if m:
            stem = first.get(url[: m.start(2) - 1])
            title = _norm_title(ch.title)
            if stem is not None and title and _norm_title(stem.title) == title:
                continue
        kept.append(ch)
    return kept


class Mixer3007Crawler(WpCategoryTemplate):
    base_url = ["https://mixer3007.wordpress.com/"]
    language = "en"

    category_search = True
    skip_locked_posts = True
    body_from_rest = True

    @property
    def api(self) -> str:
        return "https://public-api.wordpress.com/wp/v2/sites/mixer3007.wordpress.com/"

    def _api(self, path: str) -> Any:
        # The chapter list pages until a short page. A category whose post count is a multiple
        # of 100 gets one more request past the last page, which WordPress answers with HTTP 400
        # ("invalid page number"). That is the end of the list, not an error.
        try:
            return super()._api(path)
        except Exception as e:
            if _is_past_last_page(e):
                return []
            raise

    def parse_novel_extras(self, cat: Dict[str, Any], soup: PageSoup, novel: Novel) -> None:
        # The site states no status. A category whose novel page is a 404 stays without
        # author and cover (see the except below).
        novel.status = NovelStatus.unknown.value
        try:
            page = self.scraper.get_soup(f"{self.home_url}{cat['slug']}/")
        except Exception as e:
            logger.info("No novel page for %s: %s", cat["slug"], e)
            return
        og = page.find("meta", property="og:image")
        if og and og.get("content"):
            novel.cover_url = str(og.get("content") or "")
        for h in page.select(
            ".entry-content h2, .entry-content h3, .entry-content h4, .entry-content h5"
        ):
            m = _BYLINE_RE.search(h.get_text(" ", strip=True))
            if m:
                novel.author = m.group(1).strip()
                break

    def read_novel(self, novel: Novel) -> None:
        super().read_novel(novel)
        # A post can be published twice (slug and slug-N) with the same title.
        # Merge only such reposts; see _drop_reposts. Keep the first post of each.
        kept = _drop_reposts(novel.chapters)
        if len(kept) != len(novel.chapters):
            logger.info("Dropped %d repeated chapter(s)", len(novel.chapters) - len(kept))
            for i, ch in enumerate(kept, 1):
                ch.id = i
            novel.chapters = kept
