"""Candy Treats (candytreatstl.wordpress.com) - WordPress.com blog, no REST API.

Novels are listed on the ``/candies/`` page. Each novel page carries a
"Label: value" block (Author, Translator, Chapters, Content tags, Synopsis).
Its own chapter list lags behind the posts, so the chapters come from the blog
feed (``feed/?paged=N``): every post whose slug is the novel's series plus a
chapter number (``gpod-c01``, ``gpod-c02``, ...), ordered by that number.
"""

from __future__ import annotations

from html import unescape
import logging
import re
from typing import Any, cast
from urllib.parse import urlparse

from bs4 import BeautifulSoup

from lncrawl.core.models import Chapter, Novel
from lncrawl.exceptions import LNException
from lncrawl.templates.wpcom_html import WPComHTMLTemplate

logger = logging.getLogger(__name__)

_LABEL_RE = re.compile(r"^([A-Za-z][A-Za-z ]{1,20}?)\s*:\s*(.*)$")
_NAV_P_RE = re.compile(
    r"<p>(?:<[^>]+>|\s)*(?:TOC|Next|Previous|Like|Related)(?:<[^>]+>|\s)*</p>",
    re.IGNORECASE,
)
_LABELS = (
    "author",
    "translator",
    "chapters",
    "content tags",
    "tags",
    "synopsis",
    "raw",
    "op",
    "chapter",
    "nu link",
)
_FEED_MAX_PAGES = 50  # 10 posts per page
_SLUG_RE = re.compile(r"(.+)-c(\d+)")
_CHAPTER_LABEL_RE = re.compile(r"\bC\d+\b")
_SMALL_WORDS = frozenset(
    {"a", "an", "and", "as", "for", "her", "in", "my", "of", "on", "the", "to", "with"}
)
# A line of a novel page that is a title in Chinese, Japanese or Korean (no Latin letters).
_CJK_TITLE = re.compile(r"^[^A-Za-z]*[㐀-䶿一-鿿][^A-Za-z]{0,40}$")
_NON_NOVEL_RE = re.compile(r"^(uncategorized|no-category)$")


def _slug(url: str) -> str:
    return urlparse(url).path.rstrip("/").split("/")[-1]


def _chapter_no(url: str) -> tuple[str, int] | None:
    """``/2025/09/26/gpod-c01/`` -> ``("gpod", 1)``; None if the slug has no number."""
    m = _SLUG_RE.fullmatch(_slug(url))
    return (m.group(1), int(m.group(2))) if m else None


def _initials(title: str) -> set[str]:
    """Acronyms of a title: all words, and the words without small words ('Mountain and River Pillow' -> MARP, MRP)."""
    words = re.findall(r"[a-z0-9]+", title.lower())
    kept = [w for w in words if w not in _SMALL_WORDS]
    return {"".join(w[0] for w in words), "".join(w[0] for w in kept)}


def _label(title: str) -> str:
    """``Mountain and River Pillow C017`` -> ``C017``; a title with no label is kept."""
    m = _CHAPTER_LABEL_RE.search(title)
    return m.group(0) if m else title


class CandyTreatsCrawler(WPComHTMLTemplate):
    base_url = ["https://candytreatstl.wordpress.com/"]
    language = "en"
    novel_index = ["https://candytreatstl.wordpress.com/candies/"]
    novel_link_selector = "div.entry-content a[href]"
    chapter_link_re = r"/\d{4}/\d{2}/\d{2}/[^/]+/?$"
    body_selector = "div.entry-content"

    def _download_chapter_body(self, chapter: Chapter) -> str:
        return _NAV_P_RE.sub("", super()._download_chapter_body(chapter))

    def _blog_posts(self) -> list[tuple[str, str]]:
        """Every chapter-shaped post of the blog, from ``feed/?paged=N`` (newest first)."""
        out, seen = [], set()
        for page in range(1, _FEED_MAX_PAGES + 1):
            url = f"{self.home_url}feed/" + (f"?paged={page}" if page > 1 else "")
            try:
                resp = self.get_response(url)
            except Exception as e:
                code = getattr(getattr(e, "response", None), "status_code", None)
                if page == 1 or code not in (404, 410):
                    raise
                break
            items = BeautifulSoup(resp.text, "xml").find_all("item")
            if not items:
                break
            for item in items:
                link, title = item.find("link"), item.find("title")
                href = self._chapter_href(link.get_text(strip=True) if link else "", self.home_url)
                if href and href not in seen:
                    seen.add(href)
                    out.append((href, title.get_text(strip=True) if title else ""))
        return out

    def _full_chapter_list(self) -> None:
        """Replace the novel page's list with every post of the same series.

        The series is the first chapter link's slug without its number
        (``gpod-c01`` -> ``gpod``). Page link text stays as the title; other
        chapters take the ``C###`` label of their feed title. A page link outside
        the series keeps the page list unchanged.
        """
        page = [(c.url, c.title) for c in self.chapters]
        nos = [_chapter_no(u) for u, _ in page]
        if not nos or None in nos:
            return
        numbered = cast(list[tuple[str, int]], nos)
        if len({s for s, _ in numbered}) != 1:
            return
        series = numbered[0][0]
        rows: dict[str, Any] = {}
        for url, title in self._blog_posts():
            no = _chapter_no(url)
            if no and no[0] == series:
                rows[url] = (no[1], _label(title))
        for (url, title), (_, n) in zip(page, numbered):
            rows[url] = (n, title)
        ordered = sorted(rows.items(), key=lambda kv: kv[1][0])
        logger.info("Chapters: %d on the novel page, %d from the blog", len(page), len(ordered))
        self.chapters = [
            Chapter(id=i, url=u, title=t, volume=1) for i, (u, (_, t)) in enumerate(ordered, 1)
        ]

    def _work_title(self, slug: str) -> str | None:
        """Title of a category's work: a tag on every post of the category whose initials spell the slug
        ('ardse' <- 'After Raising The Daughter Of My Sworn Enemy')."""
        want = slug.replace("-", "")
        data = (
            self.get_json(
                f"https://public-api.wordpress.com/rest/v1.1/sites/{self._host}/posts/?number=100&fields=ID,tags&category={slug}"
            )
            or {}
        )
        sets = [
            {t["name"] for t in (p.get("tags") or {}).values() if t.get("name")}
            for p in data.get("posts") or []
        ]
        if not sets:
            return None
        for name in sorted(set.intersection(*sets)):
            if want in _initials(name):
                return unescape(name).strip()
        return None

    def _crawl_novels(self) -> list[dict[str, Any]]:
        """The /candies/ links, plus each WordPress category with posts that no link covers.

        A category is covered when a link title spells its slug (GPOD, MRP, ABFMPBH, TVKWHB).
        The rest (ARDSE, YC, IR, BKC) have no link: they are read from their category archive,
        titled by the category name.
        """
        try:
            rows = super()._crawl_novels()
        except LNException:
            rows = []
        keys: set[str] = set()
        for r in rows:
            keys |= _initials(r["title"])
        data = (
            self.get_json(
                f"https://public-api.wordpress.com/rest/v1.1/sites/{self._host}/categories?number=100"
            )
            or {}
        )
        for c in data.get("categories") or []:
            slug = c.get("slug", "")
            if (
                c.get("post_count", 0) <= 0
                or _NON_NOVEL_RE.match(slug)
                or slug.replace("-", "") in keys
            ):
                continue
            title = self._work_title(slug) or unescape(c["name"]).strip()
            rows.append({"title": title, "url": f"{self.home_url}category/{slug}/"})
        if not rows:
            raise LNException(f"No novels found on {self.home_url}")
        return rows

    def _read_novel(self, novel: Novel) -> None:
        super()._read_novel(novel)
        if re.search(r"/category/[^/]+/?$", self.novel_url):
            # A category archive: its title is the category name, not its first post's.
            cat = (
                self.get_json(
                    f"https://public-api.wordpress.com/rest/v1.1/sites/{self._host}/categories/slug:{_slug(self.novel_url)}"
                )
                or {}
            )
            if cat.get("name"):
                self.novel_title = unescape(cat["name"]).strip()
            self.novel_title = self._work_title(_slug(self.novel_url)) or self.novel_title
        self._full_chapter_list()
        body = self.get_soup(self.novel_url).select_one("div.entry-content")
        if not body:
            raise LNException(f"No novel page body at {self.novel_url}")
        fields: dict[str, str] = {}
        syn: list[str] = []
        alt: list[str] = []
        key = None
        for p in body.find_all(["p", "blockquote"]):
            line = " ".join(p.get_text(" ", strip=True).split())
            if not line:
                continue
            m = _LABEL_RE.match(line)
            if m and m.group(1).strip().lower() in _LABELS:
                key = m.group(1).strip().lower()
                fields.setdefault(key, m.group(2).strip())
                if key == "synopsis" and m.group(2).strip():
                    syn.append(m.group(2).strip())
                continue
            if _CJK_TITLE.match(line):
                alt.append(line)
            elif key == "synopsis" and line.upper() != "CHAPTERS":
                syn.append(line)
            elif line.upper() == "CHAPTERS":
                key = "chapters-list"
        self.novel_synopsis = "\n".join(syn).strip()
        if fields.get("author"):
            self.novel_author = fields["author"]
        if fields.get("translator"):
            self.translators = [fields["translator"]]
        self.alternative_titles = alt
        tags = fields.get("content tags") or fields.get("tags") or ""
        self.novel_tags = [t.strip().rstrip(".") for t in tags.split(",") if t.strip().rstrip(".")]
