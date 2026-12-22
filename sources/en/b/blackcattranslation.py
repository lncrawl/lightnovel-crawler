"""blackcattranslation.wordpress.com: WordPress.com blog of a fan translation group.

Route: WordPress.com public API (wordpress_com). Each novel is a category. Its series page
(linked from the home page and linking, or linked by, the category's posts) gives the title
and metadata: labelled lines (Synopsis, Author, Publisher, Raws, Status) under the page.
"""

from __future__ import annotations

from collections import Counter
import re
from typing import Any, cast
from urllib.parse import urljoin, urlparse

from bs4 import Tag

from lncrawl.core import PageSoup
from lncrawl.core.models import Chapter, Novel, NovelStatus, Volume
from lncrawl.exceptions import LNException
from lncrawl.templates.wordpress_com import WordPressComBlogTemplate
from lncrawl.utils.source_tools import drop_matching

_SITE = "blackcattranslation.wordpress.com"
_HOME = f"https://{_SITE}/"
# Site-level: 'novels' lists every novel and 'uncategorized' is WordPress's default; neither is one novel.
_NON_NOVEL = re.compile(r"^(novels|uncategorized)$", re.IGNORECASE)
_NOT_SERIES = {"category", "tag", "page", "author", "wp-content", "feed", "comments"}
_DATED = re.compile(r"/\d{4}/\d\d/\d\d/")
# Credit paragraphs at the top of a chapter ('Editor: Diya & Anna', 'Raw Converter: Chii', 'Translator: Alice').
_CREDIT = re.compile(
    r"^(Raw (?:Converter|Provider)|Editor|Translator)s?\s*:\s*(.+)$", re.IGNORECASE
)
_SPLIT_NAMES = re.compile(r"\s*(?:&|\band\b|,|/)\s*")
_ADULT = re.compile(r"\bR-?(?:18|19)\b", re.IGNORECASE)


def _path(url: str) -> str:
    return urlparse(url).path.rstrip("/")


def _links(post: dict[str, Any]) -> set[Any]:
    """Paths of the links in a post's body."""
    return {
        _path(urljoin(post["URL"], h))
        for h in re.findall(r'href="([^"]+)"', post.get("content") or "")
    }


def _page_title(soup: PageSoup) -> str:
    """Series name: og:title (the <title> adds the site name)."""
    meta = soup.select_one("meta[property='og:title']")
    raw = (
        str(meta["content"])
        if meta and meta.get("content")
        else (soup.title.get_text(" ", strip=True) if soup.title else "")
    )
    return re.split(r"\s+[|–]\s+", raw)[0].strip()


_KEYS = r"Alternative Titles|Alternative|Associated Names|Author|Artist|Translators?|Editors?|Illustrators?|Publisher|Genres?|Tags?|Type|Release Rate|Status|Raws?|Note|Main story|Side story|EXTRA"
# A label is 'Key:' with the colon: a prose line starting 'Type of...' or 'Note that...' is not one.
_LABEL = re.compile(rf"^({_KEYS})\b\s*:\s*(.*)$", re.IGNORECASE)
# The synopsis heading: bare ('Synopsis') or with a colon, the blurb's first line may follow it.
_SYNOPSIS = re.compile(r"^Synopsis\s*(?::\s*(.*))?$", re.IGNORECASE)
# Comment-block residue the line filter cannot see: a joined 'Leave a Reply Cancel reply' paragraph,
# and the pingback line ('Chapter 1 – Black Cat Translations') that starts the comments.
_JOINED_REPLY = re.compile(r"^(Leave a Reply(\s+Cancel reply)?|Cancel reply)$")
_PINGBACK = re.compile(r"^(.{0,80}\s[–-]\s)?Black Cat Translations$")
# Several 'Label: value' pairs run together in one block.
_PAIR = re.compile(rf"\b({_KEYS})\s*:\s*(.*?)(?=\s+(?:{_KEYS}|Synopsis)\s*:|$)", re.IGNORECASE)
# Inside the blurb, a label line must also be shorter than this: a longer paragraph is prose.
_BLURB_LABEL_MAX = 80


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
        syn = _SYNOPSIS.match(text)
        if syn:
            in_blurb = True
            if syn.group(1):
                blurb.append(syn.group(1))
            continue
        # In the blurb, a paragraph that starts with a long 'Key:' is prose. Other elements still go to info.
        starts = _LABEL.match(text)
        if (
            in_blurb
            and el.name == "p"
            and text
            and set(text) - set("*")
            and not (starts and len(text) < _BLURB_LABEL_MAX)
        ):
            blurb.append(text)
            continue
        if starts:
            key = starts.group(1).lower()
            in_blurb = False
            info.setdefault("raw" if key.startswith("raw") else key, starts.group(2))
        else:
            in_blurb = False
    return info, "\n".join(blurb)


_VOL = re.compile(r"^Volume (\d+)\s*(?:[–-]\s*)?")


def _split_volumes(chapters: Any) -> list[Any]:
    """Titles start with 'Volume N': that N is the chapter's volume; drop it from the title."""
    for ch in chapters:
        m = _VOL.match(ch.title)
        if m:
            ch.volume = int(m.group(1))
            ch.title = ch.title[m.end() :]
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


def _update_dropped(soup: PageSoup) -> bool:
    """A series page marks a dropped novel in a paragraph that opens with 'Update: Dropped.'"""
    return any(
        re.match(r"^Update: Dropped\.", " ".join(el.get_text(" ", strip=True).split()))
        for el in cast(Tag, soup.select_one("div.entry-content")).find_all(recursive=False)
    )


_BAD_TEXT_PATTERNS = (
    # Drop the nav line that opens and closes each chapter body.
    r"^\s*(Previous( Chapter)?\s*\|?\s*)?TOC\s*\|?\s*(Next( Chapter)?)?\s*$",
    # Comment block after the chapter: 'Leave a Reply', 'Reply', 'One response to “…”', '[…] TOC Next […]'.
    r"^\s*(Leave a Reply|Cancel reply|Reply|One response to “[^”]*”|\[…\]\s*TOC\s*\|?\s*Next\s*\[…\])\s*$",
    # Site-name watermark: '(read only on www blackcattranslation.wordpress.com)' as a whole paragraph only.
    r"^\s*\(\s*(?i:read\s+(?:only\s+)?on\s+(?:www\.?\s*)?blackcattranslation(?:\.wordpress\.com)?)\s*\)\s*$",
)


class BlackcatTranslationCrawler(WordPressComBlogTemplate):
    base_url = ["https://blackcattranslation.wordpress.com/"]
    language = "en"

    def initialize(self) -> None:
        super().initialize()
        self._cache: list[tuple[str, Any, Any]] | None = None
        self._credit_map: dict[str, tuple[Any, ...]] = {}  # category slug -> (translators, editors)

    def _credits_of(self, posts: Any) -> tuple[Any, ...]:
        """Translator and editor names from the credit paragraphs of a category's chapters."""
        found: dict[str, list[str]] = {"translator": [], "editor": []}
        for p in posts:
            root = self.make_soup(p.get("content") or "").body
            for el in root.find_all(recursive=False) if root else []:
                text = " ".join(el.get_text(" ", strip=True).split())
                m = _CREDIT.match(text) if len(text) <= 120 else None
                if m and m.group(1).lower() in found:
                    found[m.group(1).lower()] += [
                        n.strip() for n in _SPLIT_NAMES.split(m.group(2)) if n.strip()
                    ]
        return tuple(list(dict.fromkeys(found[role])) for role in ("translator", "editor"))

    def novel_key(self, post: dict[str, Any]) -> str | None:
        slugs = {slug for slug, _, _ in self._novels()}
        for c in (post.get("categories") or {}).values():
            if c["slug"] in slugs:
                return cast(str, c["slug"])
        return None

    def _novels(self) -> Any:
        """(category slug, title, series page URL) of each novel category, from the site's own pages."""
        if self._cache is None:
            pages: dict[str, Any] = {}  # series page URL -> (title, path, chapter paths)
            for a in self.get_soup(_HOME).select("a[href]"):
                url = urljoin(_HOME, str(a["href"])).split("?")[0].split("#")[0]
                segs = [s for s in _path(url).split("/") if s]
                if (
                    not url.startswith(_HOME)
                    or not 1 <= len(segs) <= 2
                    or segs[0] in _NOT_SERIES
                    or _DATED.search(url)
                    or url in pages
                ):
                    continue
                soup = self.get_soup(url)
                body = soup.select_one("div.entry-content")
                if not body:
                    continue
                chapters = {
                    _path(urljoin(url, str(x["href"])))
                    for x in body.select("a[href]")
                    if _DATED.search(str(x["href"]))
                }
                if chapters:
                    pages[url] = (_page_title(soup), _path(url), chapters)

            cats: dict[str, list[Any]] = {}
            for p in self._posts():
                for c in (p.get("categories") or {}).values():
                    cats.setdefault(c["slug"], []).append(p)
            found: dict[str, Any] = {}
            for slug, posts in cats.items():
                if _NON_NOVEL.search(slug):
                    continue
                self._credit_map[slug] = self._credits_of(posts)
                # The page that matches most posts: its chapter links, or a post linking to it.
                best = max(
                    (
                        (
                            sum(
                                1 for p in posts if _path(p["URL"]) in chapters or path in _links(p)
                            ),
                            url,
                        )
                        for url, (_, path, chapters) in pages.items()
                    ),
                    default=(0, None),
                )
                if best[1] and 2 * best[0] >= len(posts):
                    found[slug] = best[1]
            owners = Counter(found.values())
            # A page shared by two categories is navigation, not one novel's page.
            self._cache = [
                (slug, pages[url][0], url) for slug, url in found.items() if owners[url] == 1
            ]
        return self._cache

    def _novel_term(self) -> None:
        # A series may span two category IDs with one slug, which category filters miss; scan the blog.
        return None

    def _read_novel(self, novel: Novel) -> None:
        super()._read_novel(novel)
        slug = self.novel_url.rstrip("/").split("/")[-1]
        entry = next((e for e in self._novels() if e[0] == slug), None)
        if entry is None:
            raise LNException(f"Not a novel category: {self.novel_url}")
        _, raw_title, page = entry
        # A rating suffix ("(R15)", "(R18)") is kept: the site posts some series in two ratings.
        self.novel_title = raw_title
        novel.is_adult = bool(_ADULT.search(raw_title))
        self.translators, self.editors = (list(x) for x in self._credit_map.get(slug, ([], [])))

        soup = self.get_soup(page)
        info, self.novel_synopsis = _parse(soup)
        self.novel_author = info.get("author", "")
        genres = info.get("tags") or info.get("genre") or info.get("genres") or ""
        self.novel_tags = [t.strip() for t in re.split(r"[;,]", genres) if t.strip()]
        alt = (
            info.get("alternative")
            or info.get("alternative titles")
            or info.get("associated names")
        )
        if alt:
            self.alternative_titles = [alt]
        self.original_publisher = info.get("publisher") or info.get("raw")
        self.status = _status(info.get("status") or info.get("note", ""))
        if self.status == NovelStatus.unknown and _update_dropped(soup):
            self.status = NovelStatus.cancelled
        self.novel_edition = info.get("type")
        self.volumes = _split_volumes(self.chapters)
        og = soup.select_one("meta[property='og:image']")
        self.novel_cover = str(og["content"] if og else None or "")

    def _download_chapter_body(self, chapter: Chapter) -> str:
        body = super()._download_chapter_body(chapter)
        for pattern in _BAD_TEXT_PATTERNS:
            body = drop_matching(body, pattern)
        root = self.make_soup(body).body if body else None
        if not root:
            return body
        els = root.find_all(recursive=False)
        texts = [" ".join(el.get_text(" ", strip=True).split()) for el in els]
        # The comments start at the commenter's avatar, just before the first pingback line: all of it goes.
        cut = next((i for i, t in enumerate(texts) if _PINGBACK.match(t)), None)
        if cut is None:
            cut = len(els)
        else:
            while cut > 0 and not texts[cut - 1]:
                cut -= 1
        removed = False
        for i, el in enumerate(els):
            credit = len(texts[i]) <= 120 and bool(_CREDIT.match(texts[i]))
            if i >= cut or credit or (len(texts[i]) <= 80 and _JOINED_REPLY.match(texts[i])):
                el.decompose()
                removed = True
        if not removed:
            # Unchanged bodies are returned as they came, byte for byte.
            return body
        for el in root.find_all(
            "p", recursive=False
        ):  # empty <p> left behind by the removed blocks
            if not el.get_text(strip=True) and not el.find("img"):
                el.decompose()
        return "".join(str(el) for el in root.contents)
