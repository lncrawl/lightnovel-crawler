"""noveldeglace.com — French fan translations (WordPress, "tempera" theme).

Novels are the "roman" custom post type, served at ``/roman/<slug>/``. That page
carries the title, author, cover, volumes and the chapter list. The WordPress
category with the same slug holds posts from other novels too, so it is not
used for the novel data. The public ``/wp-json/wp/v2`` API is still used for
search, which works because category slugs equal roman slugs.

Each post's API ``link`` points to an announcement note, not to the chapter
text. The chapter text is served at ``/chapitre/<slug>/``, so that URL is used
as the chapter URL and as the body source.
"""

from html import unescape
import logging
import re
from typing import Any, Dict, List, Set
from urllib.parse import quote_plus, unquote, urlparse

from lncrawl.core import Chapter, CrawlerTemplate, Novel, SearchResult
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

TOME_RE = re.compile(r"Tome\s*(\d+)", re.IGNORECASE)
# Meta categories ("Publication", "Special"...) that are not novels.
META_CATEGORIES = {"publication", "special", "test", "annonce"}


class NovelDeGlace(CrawlerTemplate):
    base_url = "https://noveldeglace.com/"
    language = "fr"
    can_search = True

    # -- helpers ------------------------------------------------------- #

    def _home(self) -> str:
        return self.scraper.origin.rstrip("/") + "/"

    def _novel_url(self, slug: str) -> str:
        return f"{self._home()}roman/{slug}/"

    def _fetch_categories(self, ids: List[int]) -> Dict[int, Dict[str, Any]]:
        if not ids:
            return {}
        data = self.scraper.get_json(
            f"{self._home()}wp-json/wp/v2/categories"
            f"?include={','.join(str(i) for i in ids)}"
            "&per_page=100&_fields=id,name,slug,count"
        )
        return {c["id"]: c for c in data}

    # -- search -------------------------------------------------------- #

    def search(self, query: str) -> List[SearchResult]:
        posts = self.scraper.get_json(
            f"{self._home()}wp-json/wp/v2/posts"
            f"?search={quote_plus(query)}&per_page=20&_fields=id,title,categories"
        )
        cat_ids = sorted({c for p in posts for c in p.get("categories", [])})
        cats = self._fetch_categories(cat_ids)

        results: List[SearchResult] = []
        seen: Set[int] = set()
        for post in posts:
            candidates = [
                cats[c]
                for c in post.get("categories", [])
                if c in cats and cats[c].get("count", 0) > 0
            ]
            if not candidates:
                continue
            # Meta categories ("Publication", "Special"...) hold 1-2 posts;
            # the novel category holds the most.
            best = max(candidates, key=lambda c: c.get("count", 0))
            if best["id"] in seen:
                continue
            seen.add(best["id"])
            results.append(
                SearchResult(
                    title=unescape(best["name"]).strip(),
                    url=self._novel_url(best["slug"]),
                )
            )
        return results

    # -- novel --------------------------------------------------------- #

    def read_novel(self, novel: Novel) -> None:
        slug = unquote(urlparse(novel.url).path.rstrip("/").split("/")[-1])
        soup = self.scraper.get_soup(f"{self._home()}roman/{slug}/")

        title = soup.select_one("h1.entry-title")
        if not title:
            raise LNException(f"No novel page found for slug '{slug}'")
        novel.title = unescape(title.get_text()).strip()

        novel.author = ""
        for line in soup.select("div.line_roman"):
            label = line.find("strong")
            if label and label.get_text(strip=True).startswith("Auteur"):
                text = line.get_text(" ", strip=True)
                novel.author = text[len(label.get_text(" ", strip=True)) :].strip()
                break

        og_image = soup.find("meta", property="og:image")
        if og_image and og_image.get("content"):
            novel.cover_url = self.absolute_url(og_image["content"])

        volume_ids: Set[int] = set()
        for heading in soup.select("h4.title-roman-single"):
            volume_id = None
            volume_link = heading.find("a", href=True)
            tome = (
                re.search(r"tome-(\d+)", str(volume_link["href"])) if volume_link else None
            ) or TOME_RE.search(heading.get_text(" ", strip=True))
            if tome is not None:
                volume_id = int(tome.group(1))
            if volume_id is not None and volume_id not in volume_ids:
                volume_ids.add(volume_id)
                novel.add_volume(id=volume_id, title=f"Tome {volume_id}")

            # Only the list directly after this heading belongs to its volume.
            chapter_list = heading.next_sibling
            if not chapter_list or chapter_list.name != "ul":
                continue
            for item in chapter_list.select("li.chpt"):
                link = item.find("a", href=True)
                if not link:
                    continue
                chapter_title = unescape(link.get_text()).strip()
                entries = [(chapter_title, link["href"])]
                # Multi-part chapters link each part as its own chapter page.
                for part in item.select("span.partie-chapitre a[href]"):
                    part_title = part.get_text(strip=True)
                    entries.append((f"{chapter_title} – {part_title}", part["href"]))
                for entry_title, href in entries:
                    novel.add_chapter(
                        title=entry_title,
                        url=self.absolute_url(href, page_url=novel.url),
                        volume=volume_id,
                    )

        if not novel.chapters:
            logger.warning("No chapters found for %s", novel.url)

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(self.absolute_url(chapter.url))
        body = soup.select_one("div.entry-content-chapitre")
        if not body:
            chapter.body = ""
            return

        # Only ul elements inside share/related/nav widgets are dropped; real
        # list content in the chapter text is kept.
        # div.index is the "Table des matières" box of multi-part chapters.
        for bad in body.select(
            "script, style, button, form, input, label, footer, svg, "
            "[class*=jscolor], [class*=mistape], div.index, "
            "[class*=share] ul, [class*=related] ul, nav ul"
        ):
            bad.extract()

        # Text-colour picker widget; only drop wrappers that hold no paragraph.
        for div in body.find_all("div"):
            if not div.find("p") and "setTextColor" in str(div):
                div.extract()

        chapter.body = self.cleaner.extract_contents(body)
