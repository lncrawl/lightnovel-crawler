"""ameryedge.com (Amery Edge) — English translations, self-hosted WordPress.

One novel = one post category; its chapters are the category's posts, read
through ``WpCategoryTemplate``. Not novels: categories that have child
categories (section and grouping nodes), the site's own non-fiction sections,
the "... – Index" catalogue posts (their categories end in ``-index``), and
categories whose every post is a teaser bundle or newsletter issue.
The novel's "... – Index" post (in a ``-index`` category) gives author, synopsis
and cover.
"""

from html import unescape
import re
from typing import Any, Dict, List, Optional, Set, Tuple

from lncrawl.core import Chapter, Novel, PageSoup, SearchResult
from lncrawl.templates.wpcategory import WpCategoryTemplate

# Site sections that hold articles, not novels.
_NOT_NOVEL = {
    "articles",
    "glossaries",
    "guides",
    "interviews",
    "magazine",
    "polls",
    "uncategorized",
}
_INDEX_POST = re.compile(r"\bIndex\b(?:\s*\[[^\]]*\])?\s*$", re.IGNORECASE)
_SEPARATOR = re.compile(r"^\s*[:\-–—|~]+\s*")
_LABEL_LINE = re.compile(r"^[A-Za-z][A-Za-z ]{1,40}:$")
# A line of the chapter list that some index posts put under the blurb: "Raws", "Chapters",
# "CHAPTER 4 [TRANSLATOR]".
_CHAPTER_LIST_LINE = re.compile(
    r"^(?:raws?|chapters?):?$|^chapter\s*\d+\s*(?:\[[^\]]*\])?$", re.IGNORECASE
)


def _norm(text: str) -> str:
    """Letters and digits only, lower case: matches "Honey, Let's Go!" with "Honey Lets Go"."""
    return re.sub(r"[^a-z0-9]", "", unescape(text).lower())


# Navigation bar vocabulary ("PREVIOUS – INDEX – NEXT", "<<PREV | TOC | NEXT>>").
_NAV_WORD = r"(?:(?:pre\w*|previous|next)\s+chapter|pre\w*\s*v?|previous|next|index|toc|table of contents|home|back)"
_NAV_BLOCK = re.compile(rf"^[\W_]*{_NAV_WORD}(?:[\W_]+{_NAV_WORD})*[\W_]*$", re.IGNORECASE)
# Translator and editor credit lines.
_CREDIT_LINE = re.compile(
    r"^\s*(?:TL|ED|PR|Editors?|Translators?|Proofreaders?)\s*:", re.IGNORECASE
)
# A separator rule: dashes, stars, tildes and the like. Dots and ellipses are text.
_RULE_LINE = re.compile(r"^[\s*~\-–—_=+#•|]+$")
# WordPress poll shortcode left as text.
_POLL_SHORTCODE = re.compile(r"^\[poll\b[^\]]*\]$", re.IGNORECASE)
# Promo posts: teaser bundles and newsletter issues, matched on title and excerpt.
_PROMO = re.compile(
    r"teasers?\b.*\bbundle|bundle\b.*\bteasers?|\bnewsletter|\bedgenotes\b",
    re.IGNORECASE | re.DOTALL,
)
_BLOCK_TAGS = [
    "p",
    "div",
    "ul",
    "ol",
    "li",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "blockquote",
]


class AmeryEdgeCrawler(WpCategoryTemplate):
    base_url = ["https://ameryedge.com/"]
    language = "en"
    excluded_categories = _NOT_NOVEL

    category_search = True
    skip_locked_posts = True
    body_from_rest = True

    def initialize(self) -> None:
        super().initialize()
        self._cats_cache: Optional[List[Dict[str, Any]]] = None

    def _all_categories(self) -> List[Dict[str, Any]]:
        if self._cats_cache is not None:
            return self._cats_cache
        out: List[Dict[str, Any]] = []
        for page in range(1, 6):
            data = self._api(
                f"categories?per_page=100&page={page}&hide_empty=false"
                "&_fields=id,name,slug,link,count,description,parent"
            )
            if not isinstance(data, list) or not data:
                break
            out += data
            if len(data) < 100:
                break
        self._cats_cache = out
        return out

    def _promo_cat_ids(self, ids: List[int]) -> Set[Any]:
        """Categories whose every post is a teaser bundle or newsletter issue."""
        all_promo: Dict[Any, Any] = {}
        for page in range(1, 6):
            posts = self._api(
                f"posts?categories={','.join(map(str, ids))}&per_page=100&page={page}"
                "&_fields=title,excerpt,categories"
            )
            if not isinstance(posts, list) or not posts:
                break
            for p in posts:
                text = f"{(p.get('title') or {}).get('rendered', '')} {(p.get('excerpt') or {}).get('rendered', '')}"
                promo = bool(_PROMO.search(text))
                for cid in p.get("categories") or []:
                    all_promo[cid] = all_promo.get(cid, True) and promo
            if len(posts) < 100:
                break
        return {cid for cid, promo in all_promo.items() if promo}

    def _novel_cats(self) -> List[Dict[str, Any]]:
        cats = self._all_categories()
        grouping = {c["parent"] for c in cats if c.get("parent")}
        out: List[Any] = []
        for c in cats:
            slug = (c.get("slug") or "").lower()
            if not c.get("count") or c["id"] in grouping:
                continue
            if slug in self.excluded_categories or slug.endswith("-index"):
                continue
            out.append(c)
        if not out:
            return out
        promo = self._promo_cat_ids([c["id"] for c in out])
        return [c for c in out if c["id"] not in promo]

    def search(self, query: str) -> List[SearchResult]:
        words = query.lower().split()
        cats = [
            c
            for c in self._novel_cats()
            if all(w in unescape(c.get("name", "")).lower() for w in words)
        ]
        return [self._cat_result(c) for c in cats][:50]

    def parse_chapter_body(self, soup: PageSoup, chapter: Chapter) -> None:
        if not soup:
            return
        chapter_title = " ".join((chapter.title or "").lower().split())
        for node in soup.find_all(_BLOCK_TAGS):
            if node.find(_BLOCK_TAGS):  # a container: its children are judged alone
                continue
            text = " ".join(node.get_text(" ", strip=True).split())
            if not text:
                continue
            if len(text) <= 60 and _NAV_BLOCK.match(text):
                node.decompose()  # navigation bar
            elif len(text) < 300 and _CREDIT_LINE.match(text):
                node.decompose()  # TL / ED credits
            elif text.lower() == chapter_title:
                node.decompose()  # the chapter's own title, repeated in the body
            elif len(text) <= 5 and _RULE_LINE.match(text):
                node.decompose()  # separator rule
            elif _POLL_SHORTCODE.match(text):
                node.decompose()  # [poll id="4"] and the like
        super().parse_chapter_body(soup, chapter)

    def _index_post(self, name: str) -> Optional[Dict[str, Any]]:
        """The "<novel> – Index" post for a novel, found by title."""
        ids = [c["id"] for c in self._all_categories() if (c.get("slug") or "").endswith("-index")]
        if not ids:
            return None
        posts = self._api(
            f"posts?categories={','.join(map(str, ids))}&per_page=100&_fields=id,title,content"
        )
        if not isinstance(posts, list):
            return None
        want = _norm(name)
        for p in posts:
            title = unescape(p.get("title", {}).get("rendered", ""))
            m = _INDEX_POST.search(title)
            if m and _norm(title[: m.start()]) == want:
                return p
        return None

    def _index_fields(self, post: Dict[str, Any]) -> Tuple[str, str, Optional[str]]:
        """Author, synopsis and cover from an index post's "Label:" paragraphs."""
        soup = self.scraper.make_soup(post.get("content", {}).get("rendered", ""))
        texts = [" ".join(p.get_text(" ", strip=True).split()) for p in soup.find_all("p")]
        author, summary = "", []
        for i, text in enumerate(texts):
            if text.lower().startswith("author:") and not author:
                author = text[len("author:") :].strip() or (
                    texts[i + 1] if i + 1 < len(texts) else ""
                )
            elif text.lower().startswith("summary:"):
                rest = text[len("summary:") :].strip()
                if rest:
                    summary.append(rest)
                for t in texts[i + 1 :]:
                    # A field label or the chapter list ends the blurb.
                    if not t or _LABEL_LINE.match(t) or _CHAPTER_LIST_LINE.match(t):
                        break
                    summary.append(t)
                break
        cover = None
        for img in soup.find_all("img"):
            src = self.image_url(img)
            if src and "placeholder" not in src:
                cover = src
                break
        return author, "\n".join(summary), cover

    def read_novel(self, novel: Novel) -> None:
        super().read_novel(novel)
        index = self._index_post(novel.title)
        if index:
            author, synopsis, cover = self._index_fields(index)
            novel.author = author or novel.author
            novel.synopsis = synopsis or novel.synopsis
            novel.cover_url = cover or novel.cover_url
        name = novel.title.lower()
        kept: List[Chapter] = []
        for c in novel.chapters:
            title = c.title or ""
            if _INDEX_POST.search(title):
                continue
            # Post titles start with the novel name; the chapter title is the rest.
            if name and title.lower().startswith(name):
                title = _SEPARATOR.sub("", title[len(name) :]).strip() or title
            c.title = title
            c.id = len(kept) + 1
            c.volume = c.volume or 1
            kept.append(c)
        novel.chapters = kept
