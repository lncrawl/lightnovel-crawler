"""hui3r.wordpress.com: WordPress.com blog of a human fan-translation group (Gu Man novels).

Route: WordPress.com public API (wpcom_api). The blog files each novel under the
"Books" category: the novel categories are the children of the category whose
slug is "books" (found from the category list, not hardcoded). Author, drama, list
and challenge categories sit outside that tree. Post titles are "<Novel> – Chapter N"
or "<Novel>: <scene>", so a post in a novel category that is neither is dropped.
Novel titles come from the category names.

Metadata: the /about/ index lists "TITLE BY AUTHOR (On-going|Completed)" lines; the
line whose title matches the novel gives its author and status. A novel's
WordPress.com page, when it has one, gives the synopsis (the paragraphs after its
status line). Translator credit lines in chapter bodies are dropped.
"""

from __future__ import annotations

from collections import Counter
import html
import re
from typing import Any
from urllib.parse import unquote, urlparse

from lncrawl.core import Chapter, Novel, NovelStatus
from lncrawl.templates.wordpress_com import WordPressComBlogTemplate

_SITE = "hui3r.wordpress.com"
# A chapter-like post title (the blog's posts are "<Novel> – Chapter N", "Prologue", "Epilogue", ...).
_CHAPTER_TITLE = re.compile(
    r"\b(chapter|prologue|epilogue|extra|insert|afterword|interlude|part|volume)\b",
    re.IGNORECASE,
)
# Posts of a novel category that are not chapters: Q&A, pictorials, announcements, interviews.
_NON_CHAPTER = re.compile(
    r"questions?\s*(?:&|and)\s*answers?|q\s*&\s*a\b|pictorial|announcement|interview|press conference",
    re.IGNORECASE,
)
# /about/ index line: "TITLE BY AUTHOR (On-going)" or "TITLE (Completed)".
_ABOUT_LINE = re.compile(
    r"^(?P<title>.+?)(?:\s+BY\s+(?P<author>.+?))?\s*\((?P<status>on-?going|completed)\)$",
    re.IGNORECASE,
)
_STATUS_TAIL = re.compile(r"\s*\((?:on-?going|completed)\)\s*$", re.IGNORECASE)
# Translator credit in a body: a short paragraph ending in "(translated by …)" / "(TL …)",
# or one starting "Translator:" / "TL:".
_CREDIT_LINE = re.compile(
    r"\((?:translated|tl)\b[^()]{0,120}\)\s*$|^(?:translators?|tl)\s*[:\-–]",
    re.IGNORECASE,
)
# A paragraph that is only an uppercase heading ("BOOK TRANSLATION") ends a synopsis.
_HEADING_PARA = re.compile(r"^[A-Z0-9 ’'&.,:;!?\-]{2,40}$")


def _key(text: str) -> str:
    """Comparison key: entities and apostrophes removed, other punctuation as separators."""
    text = html.unescape(text or "").replace("\xa0", " ")
    text = re.sub(r"['’`]", "", text).lower()
    return re.sub(r"[^a-z0-9]+", "-", text).strip("-")


def _same_novel(name_key: str, title_key: str) -> bool:
    """Title key is the novel's, or starts with it (e.g. "blazing-sunlight-i" for "blazing-sunlight")."""
    return title_key == name_key or title_key.startswith(name_key + "-")


class hui3rCrawler(WordPressComBlogTemplate):
    base_url = ["https://hui3r.wordpress.com/"]
    language = "en"

    def _categories(self) -> list[dict[str, Any]]:
        if getattr(self, "_cats", None) is None:
            url = f"https://public-api.wordpress.com/rest/v1.1/sites/{_SITE}/categories?number=100"
            self._cats = self.get_json(url).get("categories") or []
        return self._cats

    def _books_id(self) -> int | None:
        """ID of the top-level category holding the novels (slug "books")."""
        for c in self._categories():
            if c.get("slug") == "books" and not c.get("parent"):
                return c.get("ID")
        return None

    def _novel_cats(self) -> list[dict[str, Any]]:
        """Child categories of the books category: one per novel."""
        books = self._books_id()
        if books is None:
            return []
        return [c for c in self._categories() if c.get("parent") == books and c.get("name")]

    def _url_slug(self) -> str | None:
        """Category slug of the novel URL (category/books/<slug>/), decoded; None for other URLs."""
        segs = [s for s in urlparse(getattr(self, "novel_url", "") or "").path.split("/") if s]
        return unquote(segs[-1]) if len(segs) >= 2 and segs[-2] == "category" else None

    def _book_names(self, post: dict[str, Any]) -> list[str]:
        books = self._books_id()
        if books is None:
            return []
        return [
            html.unescape(c["name"]).strip()
            for c in (post.get("categories") or {}).values()
            if c.get("parent") == books and c.get("name")
        ]

    def novel_key(self, post: dict[str, Any]) -> str | None:
        title = html.unescape(post.get("title") or "")
        if _NON_CHAPTER.search(title):
            return None
        names = self._book_names(post)
        if not names:
            return None
        # "<Novel>: <scene>" posts count as chapters when <Novel> names one of the post's novel categories.
        prefix = _key(title.split(":", 1)[0]) if ":" in title else ""
        titled = bool(prefix) and any(prefix == _key(n) for n in names)
        if not (_CHAPTER_TITLE.search(title) or titled):
            return None
        want = self._url_slug()
        for name in names:
            if want and _key(name) == _key(want):
                return name
        return names[0]

    def _download_chapter_body(self, chapter: Chapter) -> str:
        body = super()._download_chapter_body(chapter)
        root = self.make_soup(body).body if body else None
        if root is None:
            return body
        for el in root.find_all(["p", "h1", "h2", "h3", "h4", "h5", "h6"]):
            text = " ".join(el.get_text(" ", strip=True).split())
            if 0 < len(text) <= 200 and _CREDIT_LINE.search(text):
                el.decompose()
        return "".join(str(el) for el in root.contents)

    def read_novel(self, novel: Novel) -> None:
        super().read_novel(novel)
        want = self._url_slug()
        for c in self._novel_cats():
            if want and _key(c["name"]) == _key(want):
                novel.title = html.unescape(c["name"]).strip()
                break
        keys = self._name_keys(novel)
        author, status = self._about_entry(keys)
        if author:
            novel.author = author
        if status:
            novel.status = status.value
        synopsis = self._page_synopsis(keys, want)
        if synopsis:
            novel.synopsis = synopsis

    def _name_keys(self, novel: Novel) -> list[str]:
        """Keys the novel goes by: its category name, and the English title its chapter titles lead with
        ("Silent Separation (何以笙箫默) – …" for a category named in Chinese pinyin)."""
        lead = Counter(
            _key(re.split(r"\s*[(–:]", c.title, 1)[0]) for c in novel.chapters if c.title
        )
        keys = [_key(novel.title)] + [k for k, _ in lead.most_common(1)]
        return [k for k in dict.fromkeys(keys) if k]

    def _about_entry(self, keys: list[str]) -> tuple[str, NovelStatus | None]:
        """Author and status from the /about/ index line whose title matches the novel."""
        soup = self.get_soup(f"{self.home_url}about/")
        # One line per block: a title in a link splits its text node from the rest of the line.
        for el in soup.find_all(["h1", "h2", "h3", "h4", "li", "p"]):
            m = _ABOUT_LINE.match(
                " ".join(el.get_text(" ", strip=True).replace("\xa0", " ").split())
            )
            if not m or not any(_same_novel(k, _key(m.group("title"))) for k in keys):
                continue
            author = (m.group("author") or "").strip().title()
            ongoing = "going" in m.group("status").lower()
            return author, NovelStatus.ongoing if ongoing else NovelStatus.completed
        return "", None

    def _page_synopsis(self, keys: list[str], slug: str | None) -> str:
        """Blurb of the novel's WordPress.com page: the paragraphs after its status line."""
        url = f"https://public-api.wordpress.com/rest/v1.1/sites/{_SITE}/posts/?type=page&number=100&fields=ID,title,URL,content"
        for post in self.get_json(url).get("posts") or []:
            page_slug = unquote(urlparse(post.get("URL") or "").path.rstrip("/").split("/")[-1])
            title_key = _key(_STATUS_TAIL.sub("", html.unescape(post.get("title") or "")))
            if not (
                any(_same_novel(k, title_key) for k in keys) or (slug and page_slug == _key(slug))
            ):
                continue
            root = self.make_soup(post.get("content") or "").body
            return self._blurb(root) if root is not None else ""
        return ""

    @staticmethod
    def _blurb(root: Any) -> str:
        lines: list[str] = []
        seen_title = False
        for el in root.find_all(recursive=False):
            text = " ".join(el.get_text(" ", strip=True).split())
            if not text:
                continue
            if not seen_title and _ABOUT_LINE.match(text):
                seen_title = (
                    True  # the page's own "TITLE (Completed)" line, as a heading or paragraph
                )
                continue
            if el.name in (
                "ul",
                "ol",
                "table",
                "hr",
                "h1",
                "h2",
                "h3",
                "h4",
            ) or _HEADING_PARA.match(text):
                break
            lines.append(text)
        return "\n".join(lines)
