"""Akatsuki Translations (akatsukitranslations.com): WordPress, one category per novel.

Category names are short codes (``Dash``, ``Econ``). The title, author, synopsis and
cover come from the site's own novel page: the page (WP ``pages``) whose post links
include the category's first or last post. Categories with no novel page keep their name.
"""

import re
from typing import Any, Dict, List, Optional, Set

from lncrawl.core import Novel, PageSoup, SearchResult
from lncrawl.templates.wpcategory import WpCategoryTemplate

_POST_LINK = re.compile(r"https://akatsukitranslations\.com/([a-z0-9-]+)/")


def _slugs(page: Dict[str, Any]) -> Set[str]:
    return set(_POST_LINK.findall(page["content"]["rendered"]))


class AkatsukiCrawler(WpCategoryTemplate):
    base_url = ["https://akatsukitranslations.com/"]
    language = "en"
    excluded_categories = WpCategoryTemplate.excluded_categories | {"update"}

    skip_locked_posts = True
    body_from_rest = True

    def initialize(self) -> None:
        super().initialize()
        self._pages: Optional[List[Dict[str, Any]]] = None
        self._by_cat: Dict[int, Optional[Dict[str, Any]]] = {}
        self._catalog: Optional[List[SearchResult]] = None

    def _novel_pages(self) -> List[Dict[str, Any]]:
        if self._pages is None:
            data = self._api("pages?per_page=100&_fields=slug,title,content.rendered")
            self._pages = [p for p in data or [] if _slugs(p)]
        return self._pages

    def _novel_page(self, cat_id: int) -> Optional[Dict[str, Any]]:
        if cat_id not in self._by_cat:
            found = None
            for order in ("asc", "desc"):
                posts = (
                    self._api(
                        f"posts?categories={cat_id}&per_page=1&orderby=date&order={order}&_fields=link"
                    )
                    or []
                )
                slug = posts[0]["link"].rstrip("/").split("/")[-1] if posts else None
                found = next((p for p in self._novel_pages() if slug and slug in _slugs(p)), None)
                if found:
                    break
            self._by_cat[cat_id] = found
        return self._by_cat[cat_id]

    def _named(self, cat: Dict[str, Any]) -> Dict[str, Any]:
        page = self._novel_page(cat["id"])
        if page:
            cat["name"] = page["title"]["rendered"]
        return cat

    def _results(self) -> List[SearchResult]:
        if self._catalog is None:
            cats = [self._named(c) for c in self._categories("", 1)]
            self._catalog = [self._cat_result(c) for c in cats]
        return self._catalog

    def search(self, query: str) -> List[SearchResult]:
        q = query.lower()
        return [r for r in self._results() if q in r.title.lower()][:50]

    def novel_category(self, novel: Novel) -> Dict[str, Any]:
        return self._named(super().novel_category(novel))

    def parse_novel_extras(self, cat: Dict[str, Any], soup: PageSoup, novel: Novel) -> None:
        page = self._novel_page(cat["id"])
        if not page:
            return
        content = self.scraper.make_soup(page["content"]["rendered"])
        for h in content.find_all(["h3", "h5"]):
            label = h.get_text(strip=True)
            if label == "Author" and h.tag:
                link = h.tag.find_next("a")
                if link:
                    novel.author = link.get_text(strip=True)
            elif label == "Summary" and h.tag:
                desc = h.tag.find_next("p", class_="uagb-ifb-desc")
                if desc:
                    novel.synopsis = desc.get_text("\n", strip=True)
        for img in content.find_all("img"):
            src = str(img.get("src", "") or "")
            if "uploads" in src and "LOGO" not in src:
                # The page links covers as http://, which the site serves only over https.
                novel.cover_url = self.absolute_url(src).replace("http://", "https://", 1)
                break
