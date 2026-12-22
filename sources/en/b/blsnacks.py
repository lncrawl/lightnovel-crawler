"""blsnacks.wordpress.com: WordPress.com blog of English translations.

Route: WordPress.com public API (wordpress_com). One category per novel, named
"En - <title>"; "Fr - " categories are French and are skipped. Browse lists the
categories with posts; each novel's metadata comes from its menu page (labelled
lines: Synopsis, Author, Raw, Tags, ...).
"""

from __future__ import annotations

import difflib
from html import unescape
import re
from typing import Any, cast
from urllib.parse import urljoin

from bs4 import Tag

from lncrawl.core import PageSoup
from lncrawl.core.models import Chapter, Novel, NovelStatus, SearchResult, Volume
from lncrawl.templates.wordpress_com import (
    WordPressComBlogTemplate,
    WordPressComCatalogMixin,
)

# Site language prefix of a category name ('En - Ai wo ...') and of its slug ('en-ai-wo-...').
_LANG_PREFIX = re.compile(r"^(?:En|Fr)\s*-\s*")
_LANG_SLUG = re.compile(r"^en-")
# Smallest similarity for a menu page to stand for a category whose slug it does not repeat exactly.
_SIMILAR = 0.85
_KEYS = r"Alternative|Associated Names|Author|Artist|Publisher|Genres?|Tags?|Status|Raws?|Note|Main story|Side story|EXTRA"
_LABEL = re.compile(rf"^({_KEYS}|Synopsis)\b\s*:?\s*(.*)$", re.IGNORECASE)
# Several 'Label: value' pairs run together in one block.
_PAIR = re.compile(rf"\b({_KEYS})\s*:\s*(.*?)(?=\s+(?:{_KEYS}|Synopsis)\s*:|$)", re.IGNORECASE)
# Raw labels that are age ratings, not a publisher: 'novel18', '18+', 'R18'.
_AGE_LABEL = re.compile(r"^(novel\s*|r-?)?1[5-9]\+?$", re.IGNORECASE)
# Spaces between two CJK characters are artifacts of the site's text: '竜 王' -> '竜王'.
_CJK = r"　-〿぀-ヿ㐀-䶿一-鿿＀-￯"
_CJK_GAP = re.compile(rf"(?<=[{_CJK}])\s+(?=[{_CJK}])")
# Credit line in a chapter body: 'Translator/Editor : Léabyss', or 'Translator : Leca / Editor : Léabyss'.
_CREDIT = re.compile(
    r"^(?:Translat\s*\w*|Editor\w*)(?:\s*/\s*Editor\w*)?\s*:.{1,80}$", re.IGNORECASE
)
# One role and its name in a credit line; a role joined to 'Editor' names both a translator and an editor.
_CREDIT_PAIR = re.compile(
    r"(Translat\s*\w*|Editor\w*)(\s*/\s*Editor\w*)?\s*:\s*([^/:]+?)(?=\s*(?:/|$))",
    re.IGNORECASE,
)
_DISCORD_BUTTON = "Discord 🤗"
# Menu groups of the home page and the status each gives a novel listed in them.
_GROUP_STATUS = {
    "completed": NovelStatus.completed,
    "ongoing": NovelStatus.ongoing,
    "in progress": NovelStatus.ongoing,
}


def _parse(soup: PageSoup) -> tuple[Any, ...]:
    """Labelled lines, and the blurb: the paragraphs after 'Synopsis' up to the next label."""
    info: dict[str, str] = {}
    blurb: list[str] = []
    in_blurb = False
    for el in cast(Tag, soup.select_one("div.entry-content")).find_all(recursive=False):
        text = " ".join(el.get_text(" ", strip=True).split())
        pairs = _PAIR.findall(text)
        if len(pairs) > 1:
            for key, value in pairs:
                info.setdefault(
                    "raw" if key.lower().startswith("raw") else key.lower(),
                    value.strip(),
                )
            in_blurb = False
            continue
        m = _LABEL.match(text)
        if m:
            key = m.group(1).lower()
            in_blurb = key == "synopsis"
            if in_blurb:
                if m.group(2):
                    blurb.append(m.group(2))
            else:
                info.setdefault("raw" if key.startswith("raw") else key, m.group(2))
        elif in_blurb and el.name == "p" and text and set(text) - set("*"):
            blurb.append(text)
        else:
            in_blurb = False
    return info, "\n".join(blurb)


_VOL = re.compile(r"^Volume (\d+)\s*(?:[–-]\s*)?")
_SIDE = re.compile(r"^Side stor(?:y|ies)\s*(\d+)\s*(?:[–-]\s*)?", re.IGNORECASE)


def _split_volumes(chapters: Any) -> list[Any]:
    """Volume of each chapter, read from its title prefix, which is then dropped.

    'Volume N' is volume N. 'Side story N' is its own volume after the last main
    volume. A title with no prefix (BONUS, Characters) keeps the previous chapter's
    volume; before any prefix it is volume 1.
    """
    main = 1
    for ch in chapters:
        m = _VOL.match(ch.title)
        if m:
            main = max(main, int(m.group(1)))
    current = 1
    for ch in chapters:
        m, s = _VOL.match(ch.title), _SIDE.match(ch.title)
        if m:
            current = int(m.group(1))
            ch.title = ch.title[m.end() :]
        elif s:
            current = main + int(s.group(1))
            ch.title = ch.title[s.end() :]
        ch.volume = current
    return [Volume(id=i) for i in sorted({ch.volume for ch in chapters})]


def _status(text: str) -> NovelStatus:
    t = text.lower()
    for word, status in (
        ("complet", NovelStatus.completed),
        ("ongoing", NovelStatus.ongoing),
        ("hiatus", NovelStatus.hiatus),
        ("drop", NovelStatus.cancelled),
        ("cancel", NovelStatus.cancelled),
    ):
        if word in t:
            return status
    return NovelStatus.unknown


class BlsnacksCrawler(WordPressComCatalogMixin, WordPressComBlogTemplate):
    base_url = ["https://blsnacks.wordpress.com/"]
    language = "en"
    non_novel_re = re.compile(r"^(?:no-category|uncategorized|non-classe|fr-)")

    def novel_key(self, post: dict[str, Any]) -> str | None:
        for c in (post.get("categories") or {}).values():
            if not self.non_novel_re.match(c["slug"]):
                return cast(str, c["name"])
        return None

    def _catalog(self) -> Any:
        """Categories with a menu page. The URL is the category's (chapters are read by it), the title is the page's name."""
        if getattr(self, "_catalog_cache", None) is None:
            pages = self._menu_pages()
            self._catalog_cache = [
                SearchResult(
                    title=_LANG_PREFIX.sub("", unescape(c["name"]).strip()),
                    url=f"{self.home_url}category/{c['slug']}/",
                    info=f"{c.get('post_count', 0)} posts",
                )
                for c in self._categories()
                if self._page_for(c, pages)
            ]
        return self._catalog_cache

    def _page_for(self, cat: dict[str, Any], pages: dict[str, str]) -> str | None:
        """Menu page of a category: the same slug without 'en-', else the most similar page slug
        (the site spells 'kemonotachi' and 'kemenotachi', and 'hyperventilation-2' for hyperventilation)."""
        key = _LANG_SLUG.sub("", cat.get("slug", ""))
        if key in pages:
            return pages[key]
        if not pages:
            return None
        best = max(pages, key=lambda s: difflib.SequenceMatcher(None, key, s).ratio())
        if difflib.SequenceMatcher(None, key, best).ratio() >= _SIMILAR:
            return pages[best]
        return None

    def _read_novel(self, novel: Novel) -> None:
        super()._read_novel(novel)
        slug = self.novel_url.rstrip("/").split("/")[-1]
        self.novel_title = _LANG_PREFIX.sub("", self.novel_title)
        name = re.escape(self.novel_title).replace(
            "'", "['’]"
        )  # site titles may use a curly apostrophe
        skip = re.compile(rf"^{name}[\s:\-–]*", re.IGNORECASE)
        for ch in self.chapters:
            ch.title = skip.sub("", ch.title)
        self.volumes = _split_volumes(self.chapters)
        self.translators, self.editors = self._credits()

        page = self._page_for({"slug": slug}, self._menu_pages())
        soup = self.get_soup(page) if page else None
        info_any, self.novel_synopsis = _parse(soup) if soup else ({}, "")
        info = cast(dict[str, str], info_any)
        self.novel_author = info.get("author", "")
        genres = info.get("tags") or info.get("genre") or info.get("genres") or ""
        self.novel_tags = [t.strip() for t in re.split(r"[;,]", genres) if t.strip()]
        alt = info.get("alternative") or info.get("associated names")
        if alt:
            self.alternative_titles = [_CJK_GAP.sub("", alt)]
        raw = info.get("raw", "").strip()
        novel.is_adult = bool(_AGE_LABEL.match(raw))  # 'novel18' or '18+' in the Raw line
        if novel.is_adult:
            raw = ""
        self.original_publisher = raw or None
        self.status = self._menu_status().get(page.rstrip("/") if page else "") or _status(
            info.get("status", "")
        )
        og = soup.select_one("meta[property='og:image']") if soup else None
        self.novel_cover = cast(str, og["content"]) if og else None

    def _menu_status(self) -> dict[str, Any]:
        """Series page URL -> status, from the home menu's 'Completed' and 'Ongoing' groups."""
        if getattr(self, "_status_cache", None) is None:
            out: dict[str, Any] = {}
            for group in self.get_soup(self.home_url).select("a[href]"):
                status = _GROUP_STATUS.get(
                    " ".join(group.get_text(" ", strip=True).lower().split())
                )
                if status is None or not group.parent:
                    continue
                for a in group.parent.select("a[href]"):
                    href = (
                        urljoin(self.home_url, str(a["href"]))
                        .split("?")[0]
                        .split("#")[0]
                        .rstrip("/")
                    )
                    if href != urljoin(self.home_url, str(group["href"])).rstrip("/"):
                        out.setdefault(href, status)
            self._status_cache = out
        return self._status_cache

    def _credits(self) -> tuple[Any, ...]:
        """Translators and editors named on the credit line of the chapter bodies, first appearance first."""
        translators, editors = [], []
        for body in self._bodies.values():
            for p in self.make_soup(body).find_all("p"):
                line = " ".join(p.get_text(" ", strip=True).split())
                if not _CREDIT.match(line):
                    continue
                for role, both, name in _CREDIT_PAIR.findall(line):
                    name = name.strip()
                    if not name:
                        continue
                    if (role.lower().startswith("translat") or both) and name not in translators:
                        translators.append(name)
                    if (role.lower().startswith("editor") or both) and name not in editors:
                        editors.append(name)
                break
        return translators, editors

    def _download_chapter_body(self, chapter: Chapter) -> str:
        """The base body, without the 'Translator/Editor' credit line and the 'Discord 🤗' button."""
        body = super()._download_chapter_body(chapter)
        if not body:
            return body
        soup = self.make_soup(body)
        for el in soup.find_all(["p", "div"]):
            text = " ".join(el.get_text(" ", strip=True).split())
            if text == _DISCORD_BUTTON or _CREDIT.match(text):
                el.decompose()
        return self.cleaner.extract_contents(soup.body)
