"""am4lynne.wordpress.com: WordPress.com blog, one category = one novel.

Catalog: the blog's categories with posts (WordPress.com public API), minus the
site's own buckets (Novel Index, Uncategorized). Chapters: the posts of the novel's
category, oldest first, read by WordPressComBlogTemplate. Posts that carry a site
bucket (the Novel Index entries) are not chapters. The novel's Novel Index post gives
author, status, synopsis and cover.
"""

from __future__ import annotations

from html import unescape
import re
import threading
from typing import Any
from urllib.parse import urlparse

from lncrawl.core import PageSoup
from lncrawl.core.models import Chapter, Novel, NovelStatus
from lncrawl.templates.wordpress_com import (
    WordPressComBlogTemplate,
    WordPressComCatalogMixin,
)

_NON_NOVEL_RE = re.compile(r"(novel-index|uncategorized|no-category|announcements?)")
_KEYS = r"Description|Status|Author|Artist|TL/Edit|Translator|Editor|Genres?|Tags?|Note|Raws?|Table of Contents"
_LABEL = re.compile(
    rf"\b({_KEYS})\s*:\s*(.*?)(?=\s+(?:{_KEYS})\s*:|\s+Table of Contents|$)",
    re.IGNORECASE,
)
# Navigation line at the end of a post ('Previous | Table of Contents | Next').
_NAV_RE = re.compile(r"^(previous|prev)\b.*\b(contents?|next)\b", re.IGNORECASE)
_STATUS_RE = re.compile(r"^(ongoing|completed|hiatus|cancelled|dropped)\b", re.IGNORECASE)
# Greeting and sign-off repeated in every chapter; a real note about the story is not matched.
_BOILER_RE = re.compile(
    r"^(hello everyone\b|if you have any (suggestions?|feedback|novel/series request)\b"
    r"|thanks? for reading\b|enjoy!?$|important announcements?\b)",
    re.IGNORECASE,
)
# Credit line inside a chapter ('TL/Edit : Name'): the names are recorded, the line dropped.
_CREDIT_RE = re.compile(
    r"^(tl\s*/\s*edit|tl|translators?|editors?|edit|author|artist)\s*:\s*(.+)$",
    re.IGNORECASE,
)
_NAME_SPLIT_RE = re.compile(r"\s*(?:,|&| and )\s*")
_CREDIT_LOCK = threading.Lock()


def _names(raw: str) -> list[Any]:
    return [n.strip() for n in _NAME_SPLIT_RE.split(raw or "") if n.strip()]


def _text(html: str) -> str:
    return unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html or ""))).strip()


class Am4LynneCrawler(WordPressComCatalogMixin, WordPressComBlogTemplate):
    base_url = ["https://am4lynne.wordpress.com/"]
    language = "en"
    non_novel_re = _NON_NOVEL_RE
    category_fallback = True

    def _record_credit(self, label: str, raw: str) -> None:
        if len(raw) > 120:
            return
        lab = re.sub(r"\s+", "", label).lower()
        names = _names(raw)
        if not names or lab in ("author", "artist"):
            return
        with _CREDIT_LOCK:
            if lab in ("tl/edit", "tl", "translator", "translators"):
                self.translators = list(getattr(self, "translators", None) or [])
                self.translators += [n for n in names if n not in self.translators]
            if lab in ("tl/edit", "editor", "editors", "edit"):
                self.editors = list(getattr(self, "editors", None) or [])
                self.editors += [n for n in names if n not in self.editors]

    def _strip_boilerplate(self, soup: PageSoup) -> None:
        for el in soup.find_all(["blockquote", "cite", "p", "div", "span", "li"]):
            text = " ".join(el.get_text(" ", strip=True).split())
            if not text or len(text) > 250:
                continue
            if _BOILER_RE.match(text):
                el.decompose()
                continue
            m = _CREDIT_RE.match(text)
            if m:
                self._record_credit(m.group(1), m.group(2))
                el.decompose()

    def _download_chapter_body(self, chapter: Chapter) -> str:
        html = super()._download_chapter_body(chapter)
        soup = self.make_soup(html)
        self._strip_boilerplate(soup)
        for para in soup.find_all("p"):
            text = para.get_text(" ", strip=True)
            if not text and not para.find("img") or _NAV_RE.match(text) and len(text) < 200:
                para.decompose()
        return self.cleaner.extract_contents(soup.body or soup)

    def _page_for(self, cat: dict[str, Any], pages: dict[str, Any]) -> str | None:
        # The menu links are post URLs, not the novel: a novel is its category page.
        return f"{self.home_url}category/{cat['slug']}/" if cat.get("slug") else None

    def novel_key(self, post: dict[str, Any]) -> str | None:
        cats = list((post.get("categories") or {}).values())
        if any(_NON_NOVEL_RE.fullmatch(c.get("slug", "")) for c in cats):
            return None
        names = [unescape(c["name"]).strip() for c in cats if c.get("name")]
        return names[0] if names else None

    def _read_novel(self, novel: Novel) -> None:
        super()._read_novel(novel)
        # The Novel Index entry of this novel: the post in the 'Novel Index' bucket
        # that carries the novel's own category name.
        host = urlparse(self.home_url).netloc
        data = self.get_json(
            f"https://public-api.wordpress.com/rest/v1.1/sites/{host}/posts/"
            "?category=novel-index&number=100&fields=ID,title,URL,content,featured_image,categories,tags&order=ASC"
        )
        for post in data.get("posts") or []:
            cats = [unescape(c.get("name", "")) for c in (post.get("categories") or {}).values()]
            if self.novel_title in cats:
                self._parse_index(post)
                break

    def _parse_index(self, post: dict[str, Any]) -> None:
        text = _text(post.get("content") or "")
        fields: dict[str, Any] = {}
        for key, value in _LABEL.findall(text):
            fields.setdefault(key.lower(), value.strip())
        if fields.get("author"):
            self.novel_author = fields["author"]
        if fields.get("status"):
            m = _STATUS_RE.match(fields["status"])
            if m:
                self.status = NovelStatus.__members__.get(m.group(1).lower(), NovelStatus.unknown)
        if fields.get("description"):
            self.novel_synopsis = fields["description"]
        tl_edit = fields.get("tl/edit")
        tl = tl_edit or fields.get("translator") or fields.get("tl")
        if tl:
            self.translators = _names(tl)
        ed = fields.get("editor") or fields.get("edit") or tl_edit
        if ed:
            self.editors = _names(ed)
        raw = fields.get("genres") or fields.get("genre") or fields.get("tags") or fields.get("tag")
        tags = [g.strip() for g in (raw or "").split(",") if g.strip()]
        tags += [t.get("name", "").strip() for t in (post.get("tags") or {}).values()]
        tags = list(dict.fromkeys(t for t in tags if t))
        if tags:
            self.novel_tags = tags
        cover = post.get("featured_image") or self._index_cover(post)
        if cover:
            self.novel_cover = cover

    def _index_cover(self, post: dict[str, Any]) -> str | None:
        """Cover of an index post when the post has no featured image.

        The first real upload in its content, else its og:image. Gravatars and the
        site logo are not covers.
        """
        soup = self.make_soup(post.get("content") or "")
        for img in soup.find_all("img"):
            src = str(img.get("src") or "" or "")
            if "/wp-content/uploads/" in src and "gravatar" not in src:
                return src
        if post.get("URL"):
            try:
                meta = self.get_soup(post["URL"]).find("meta", property="og:image")
            except Exception:  # noqa: BLE001 -- source parsing is best-effort: any failure degrades to the documented fallback instead of failing the crawl
                return None
            src = str(meta.get("content") if meta else None or "")
            if src and "/wp-content/uploads/" in src:
                return src
        return None
