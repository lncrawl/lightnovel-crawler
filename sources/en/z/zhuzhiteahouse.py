"""Zhuzhi Teahouse (zhuzhiteahouse.com).

WordPress on the REST API: one category per novel, one post per chapter. Some
chapters are Patreon-only. Their body is a stub ("To view this content, you must
be a member of Zhuzhi Teahouse Patreon") and the post is not password-protected,
so the REST ``protected`` flag misses them. The list excerpt carries the same
stub, so locked chapters are found at list time and skipped, and counted in the
log. In the sampled catalog, 7 of 19 novels have a locked tail (1107 of 3443
chapters); the other 12 are fully free.

The novel page is the WP page ``/<slug>/`` with the same slug as the category.
It lists the original title, translator, author, total / free / paid chapter
counts, status and the one-line summary.
"""

from html import unescape
import logging
import re
from typing import Any, Dict, List, Set

from lncrawl.core import Chapter, Novel, PageSoup, Volume
from lncrawl.core.models import NovelStatus
from lncrawl.templates.wpcategory import WpCategoryTemplate

logger = logging.getLogger(__name__)

_PATREON_RE = re.compile(r"To view this content|Patreon", re.IGNORECASE)
_STATUS = {"completed": NovelStatus.completed, "ongoing": NovelStatus.ongoing}


class ZhuzhiTeahouseCrawler(WpCategoryTemplate):
    base_url = ["https://zhuzhiteahouse.com/"]
    language = "en"
    has_mtl = False

    category_search = True
    body_from_rest = True

    locked_body_re = re.compile(
        r"To view this content, you must be a member|Premium Chapter Locked|This chapter is locked",
        re.IGNORECASE,
    )

    def read_novel(self, novel: Novel) -> None:
        cat = self.novel_category(novel)
        self._category = cat
        novel.title = cat["name"].strip()
        posts: List[Dict[str, Any]] = []
        for page in range(1, 51):
            data = self._api(
                f"posts?categories={cat['id']}&per_page=100&page={page}"
                "&orderby=date&order=asc&_fields=id,link,title,content.protected,excerpt.rendered"
            )
            if not isinstance(data, list) or not data:
                break
            posts += data
            if len(data) < 100:
                break

        locked = 0
        seen: Set[str] = set()
        for p in posts:
            title = unescape(p.get("title", {}).get("rendered", "")).strip()
            excerpt = (p.get("excerpt") or {}).get("rendered", "")
            if (p.get("content") or {}).get("protected") or _PATREON_RE.search(excerpt):
                locked += 1
                continue
            if p["link"] in seen:
                continue
            seen.add(p["link"])
            novel.chapters.append(
                Chapter(
                    id=len(novel.chapters) + 1,
                    title=title,
                    url=p["link"],
                    volume=1,
                    post_id=p["id"],
                )
            )
        if locked:
            logger.info("Skipped %d Patreon-locked chapter(s) of %s", locked, novel.url)
        novel.volumes = [Volume(id=1)]
        self.parse_novel_extras(cat, PageSoup(), novel)

    def parse_novel_extras(self, cat: Dict[str, Any], soup: PageSoup, novel: Novel) -> None:
        slug = cat["slug"]
        page = self.scraper.get_soup(f"{self.home_url}{slug}/")
        body = page.select_one("div.entry-content")
        if not body:
            return
        lines = [x.strip() for x in body.get_text("\n").split("\n") if x.strip()]

        for i, line in enumerate(lines):
            if line == "by" and i + 1 < len(lines):
                novel.author = lines[i + 1]
            if line == "Status" and i + 1 < len(lines):
                value = lines[i + 1].lower()
                novel.status = next(
                    (s for k, s in _STATUS.items() if value.startswith(k)),
                    NovelStatus.unknown,
                ).value
                self._read_blurb(lines[i + 2 :], novel)
                break

        img = body.select_one("img[src*='wp-content/uploads']")
        if img:
            novel.cover_url = self.image_url(img)

    def _read_blurb(self, lines: List[str], novel: Novel) -> None:
        # Some novels put a bracketed tag line before the blurb; some start the
        # blurb with "One-line Summary:". Both precede the synopsis body.
        if lines and lines[0].startswith("[") and lines[0].endswith("]"):
            novel.tags = [t.strip() for t in lines[0][1:-1].split("+") if t.strip()]
            lines = lines[1:]
        blurb = []
        for line in lines:
            if line.startswith(("Setting Notes", "Share", "Like this", "Related")):
                break
            if line.lower().startswith("one-line summary"):
                tail = line.split(":", 1)[1].strip() if ":" in line else ""
                if tail:
                    blurb.append(tail)
                continue
            blurb.append(line)
        if blurb:
            novel.synopsis = "\n".join(blurb)
