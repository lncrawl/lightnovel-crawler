"""nirvanatales.com - English web novel translations, self-hosted WordPress.

One post category = one novel; posts are chapters. Chapters behind the site's coin paywall
show only a "Please Login to Buy Points" prompt in place of the text. The list call already
returns each post's body, so these are skipped when the list is read and counted in the log
(per novel). A novel with some locked chapters stays listed. Chapter titles lose the novel
name prefix. The cover comes from the novel's category page; the site exposes no per-novel genres.
"""

from html import unescape
import logging
import re
from typing import Any, Dict, List, Set
from urllib.parse import urljoin

from lncrawl.core import Chapter, Novel, PageSoup, Volume
from lncrawl.templates.wpcategory import WpCategoryTemplate

logger = logging.getLogger(__name__)

# Coin-paywall prompt that replaces the text of a locked chapter.
_LOCKED = re.compile(r"Please Login to Buy Points", re.IGNORECASE)
# A locked post's whole text is the prompt; a longer text is a real chapter that quotes it.
_LOCKED_MAX = 300


class NirvanaTalesCrawler(WpCategoryTemplate):
    base_url = ["https://nirvanatales.com/"]
    language = "en"
    locked_body_re = _LOCKED

    category_search = True
    body_from_rest = True

    def read_novel(self, novel: Novel) -> None:
        cat = self.novel_category(novel)
        self._category = cat
        novel.title = unescape(cat["name"]).strip()
        if cat.get("description"):
            novel.synopsis = str(cat["description"]).strip()
        locked = 0
        seen: Set[str] = set()
        for p in self._category_posts(cat):
            title = unescape(p.get("title", {}).get("rendered", "")).strip()
            if (
                (p.get("content") or {}).get("protected")
                or (self.locked_title_re and self.locked_title_re.search(title))
                or self._is_locked_post(p)
            ):
                locked += 1
                continue
            if p["link"] in seen:
                continue
            seen.add(p["link"])
            novel.chapters.append(
                Chapter(
                    id=len(novel.chapters) + 1,
                    title=_strip_novel_prefix(title, novel.title),
                    url=p["link"],
                    volume=1,
                    post_id=p["id"],
                )
            )
        if locked:
            logger.info("Skipped %d locked chapter(s) of %s", locked, novel.url)
        novel.volumes = [Volume(id=1)]
        self.parse_novel_extras(cat, PageSoup(), novel)

    def _category_posts(self, cat: Dict[str, Any]) -> List[Dict[str, Any]]:
        """Every post of the category, oldest first, with the body in the list call."""
        posts: List[Dict[str, Any]] = []
        for page in range(1, 51):
            data = self._api(
                f"posts?categories={cat['id']}&per_page=100&page={page}"
                "&orderby=date&order=asc&_fields=id,link,title,content.protected,content.rendered"
            )
            if not isinstance(data, list) or not data:
                break
            posts += data
            # Stop at the category's post count too: when it is a multiple of 100,
            # WordPress answers the page after the last one with HTTP 400.
            if len(data) < 100 or len(posts) >= cat.get("count", float("inf")):
                break
        return posts

    def _is_locked_post(self, p: Dict[str, Any]) -> bool:
        html = (p.get("content") or {}).get("rendered") or ""
        text = " ".join(self.scraper.make_soup(html).get_text(" ", strip=True).split())
        return len(text) <= _LOCKED_MAX and bool(_LOCKED.search(text))

    def parse_novel_extras(self, cat: Dict[str, Any], soup: PageSoup, novel: Novel) -> None:
        """Cover from the novel's category page: the image whose alt text is the novel's name.
        Genres are not set: the site's genre links are in a sidebar shared by every page, and the
        posts carry no genre field in the API, so no per-novel genre is available."""
        page = self.scraper.get_soup(novel.url)
        name = (novel.title or "").strip().lower()
        for img in page.find_all("img"):
            alt = unescape(str(img.get("alt") or "")).strip().lower()
            if alt and alt == name and img.get("src"):
                novel.cover_url = urljoin(novel.url, str(img["src"]))
                break


def _strip_novel_prefix(title: str, novel: str) -> str:
    if not novel:
        return title
    rest = re.sub(rf"^\s*{re.escape(novel)}\s*[-–—:|]*\s*", "", title, flags=re.IGNORECASE).strip()
    return rest or title
