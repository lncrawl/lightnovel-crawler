"""kinokura.wordpress.com (Kinokura Translation) - human translations of Japanese web novels.

WordPress.com blog. Each novel is a post category and its chapters are the posts
(``WpCategoryTemplate``), read through the public WordPress.com API
(``public-api.wordpress.com/wp/v2/sites/<host>/``) because the blog host itself
answers browsers with a checking challenge.

The novel page (same slug as the category, with a few spelling variants) carries
the cover, the alternative titles and the description. The description is often
offered twice ("From the raw" / "From Novel Update"); the first version is kept.
Chapter bodies end with a translator note about Discord and a "Table of Content"
button, which are dropped.
"""

import difflib
from html import unescape
import logging
import re
from typing import Any, Dict, List
from urllib.parse import quote_plus

from lncrawl.core import Chapter, Novel, PageSoup
from lncrawl.templates.wpcategory import WpCategoryTemplate

logger = logging.getLogger(__name__)

_ALT_HEAD_RE = re.compile(r"^Alternative Titles?\s*:\s*(.*)$", re.IGNORECASE)
_DESC_HEAD_RE = re.compile(r"^Description\s*:?\s*(.*)$", re.IGNORECASE)
_AUTHOR_RE = re.compile(
    r"original author,?\s*([^,.;]+?)(?:-sensei)?\s*(?:,| if you|$)", re.IGNORECASE
)
_TOC_RE = re.compile(r"^table of contents?$", re.IGNORECASE)
_PROMO_RE = re.compile(r"discord|ko-?fi|patreon", re.IGNORECASE)
_SRC_HINT_RE = re.compile(
    r"^(?:description\s*)?\(?(?:from (?:the (?:raw|source)|novel ?update[^\n)]*)|from the ln)\)?\s*",
    re.IGNORECASE,
)
_STOP_RE = re.compile(
    r"^(?:credits to the original author|table of contents?|previous\s*next$|previous$|next$)",
    re.IGNORECASE,
)
_WP_UPLOADS_RE = re.compile(r"^https://([^/]+\.wordpress\.com)/wp-content/uploads/(.+)$")


def _photon(url: str) -> str:
    """WordPress.com uploads answer the scraper with 403; Photon serves the same file."""
    clean = url.split("?")[0]
    m = _WP_UPLOADS_RE.match(clean)
    if m is None:
        return clean
    return f"https://i0.wp.com/{m.group(1)}/wp-content/uploads/{m.group(2)}?ssl=1"


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", unescape(text).lower())


def _text(tag: PageSoup) -> str:
    return " ".join(tag.get_text(" ", strip=True).split())


class KinokuraCrawler(WpCategoryTemplate):
    base_url = ["https://kinokura.wordpress.com/"]
    language = "en"
    excluded_categories = {
        "uncategorized",
        "announcements",
        "announcement",
        "news",
        "teasers",
        "teaser",
        "updates",
    }

    category_search = True
    skip_locked_posts = True
    body_from_rest = True

    @property
    def api(self) -> str:
        return "https://public-api.wordpress.com/wp/v2/sites/kinokura.wordpress.com/"

    def read_novel(self, novel: Novel) -> None:
        super().read_novel(novel)
        # Chapter titles are "<novel> ch N" / "<novel> - <subtitle>": drop the novel prefix.
        name = r"\s+".join(re.escape(w) for w in novel.title.split())
        prefix = re.compile(rf"^{name}\s*(?:ch(?:apter)?\b\.?\s*|[-–—:]\s*)?", re.IGNORECASE)
        for ch in novel.chapters:
            ch.title = prefix.sub("", ch.title or "").strip()

    def parse_novel_extras(self, cat: Dict[str, Any], soup: PageSoup, novel: Novel) -> None:
        page = self._novel_page(cat)
        if page is None:
            return
        content = self.scraper.make_soup(page)
        img = content.select_one("img")
        if img:
            orig = img.get("data-orig-file") or self.image_url(img)
            if orig:
                novel.cover_url = _photon(str(orig))

        alt: List[str] = []
        synopsis: List[str] = []
        in_alt = False
        in_desc = False
        details = content.select("details")
        first_details = details[0] if details else None
        first_tag = first_details.tag if first_details else None
        for el in content.find_all(["p", "h1", "h2", "h3"]):
            if first_tag is not None and any(p.tag is first_tag for p in el.parents()):
                continue
            text = _text(el)
            if not text:
                continue
            m_alt = _ALT_HEAD_RE.match(text)
            if m_alt:
                in_alt, in_desc = True, False
                if m_alt.group(1).strip():
                    alt.append(m_alt.group(1).strip())
                continue
            m_desc = _DESC_HEAD_RE.match(text)
            if m_desc:
                in_desc, in_alt = True, False
                rest = _SRC_HINT_RE.sub("", m_desc.group(1).strip())
                if rest:
                    synopsis.append(rest)
                continue
            if in_alt:
                if _DESC_HEAD_RE.match(text):
                    in_alt = False
                else:
                    alt.append(text)
                    continue
            if in_desc:
                if _STOP_RE.match(text):
                    in_desc = False
                    continue
                cleaned = _SRC_HINT_RE.sub("", text)
                if cleaned.strip():
                    synopsis.append(cleaned)

        if first_details:
            parts = [_text(p) for p in first_details.find_all("p")]
            synopsis = [p for p in parts if p and not _STOP_RE.match(p)]

        if synopsis:
            novel.synopsis = "\n\n".join(synopsis).strip()
        titles = [t for t in alt if t.lower() != novel.title.lower()]
        if titles:
            novel.alternative_titles = titles

        whole = " ".join(_text(p) for p in content.find_all("p"))
        m = _AUTHOR_RE.search(whole)
        if m:
            author = m.group(1).strip()
            author = re.sub(r"-sensei$", "", author, flags=re.IGNORECASE).strip()
            if author and len(author) < 80:
                novel.author = author

    def _novel_page(self, cat: Dict[str, Any]) -> str:
        data = self._api(
            f"pages?slug={quote_plus(str(cat.get('slug', '')))}&_fields=content.rendered"
        )
        if isinstance(data, list) and data:
            return str((data[0].get("content") or {}).get("rendered") or "")
        # A few series pages slug their title differently ('...genjitsusugisha',
        # '...shoukougun-3'): take the closest page by slug / title.
        pages = self._api("pages?per_page=100&_fields=slug,title,content.rendered")
        if not isinstance(pages, list) or not pages:
            return ""
        want_slug = str(cat.get("slug", ""))
        want_title = _norm(str(cat.get("name", "")))

        def common_prefix(a: str, b: str) -> int:
            return next(
                (i for i, (x, y) in enumerate(zip(a, b)) if x != y),
                min(len(a), len(b)),
            )

        def eligible(pg: Dict[str, Any]) -> bool:
            # A fallback pick needs evidence beyond bare slug similarity:
            # an exact title match, one slug containing the other ('-3'),
            # or a shared slug prefix of at least 8 chars (spelling drift
            # like 'genjitsushugisha' vs 'genjitsusugisha').
            slug = str(pg.get("slug", ""))
            title = _norm(str((pg.get("title") or {}).get("rendered", "")))
            return bool(
                title == want_title
                or slug.startswith(want_slug)
                or want_slug.startswith(slug)
                or common_prefix(slug, want_slug) >= 8
            )

        def score(pg: Dict[str, Any]) -> float:
            slug = str(pg.get("slug", ""))
            title = _norm(str((pg.get("title") or {}).get("rendered", "")))
            if slug == want_slug or title == want_title:
                return 1.0
            if slug.startswith(want_slug) or want_slug.startswith(slug):
                return 0.9
            return difflib.SequenceMatcher(None, slug, want_slug).ratio()

        candidates = [pg for pg in pages if eligible(pg)]
        if not candidates:
            return ""
        best = max(candidates, key=score)
        if score(best) < 0.8:
            return ""
        logger.info(
            "Novel page for category %s resolved by fallback to page slug %s",
            want_slug,
            best.get("slug", ""),
        )
        return str((best.get("content") or {}).get("rendered") or "")

    def parse_chapter_body(self, soup: PageSoup, chapter: Chapter) -> None:
        if not soup:
            return
        for el in list(soup.find_all(["p", "div", "figure"])):
            if not el or not el.parent:
                continue
            text = _text(el)
            if el.name == "figure":
                src = " ".join(str(i.get("src") or "") for i in el.find_all("img"))
                if _PROMO_RE.search(src):
                    el.decompose()
                continue
            if (
                text
                and len(text) < 200
                and (
                    _TOC_RE.match(text)
                    or (
                        el.name == "p"
                        and _PROMO_RE.search(text)
                        and re.match(r"^(tn|tl|t/n)\b", text, re.IGNORECASE)
                    )
                )
            ):
                el.decompose()
        chapter.body = self.cleaner.extract_contents(soup)
