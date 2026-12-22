"""www.blogdoamonnovels.com (Blog do Amon Novels) — pt-BR translations,
Blogger on a custom domain, one label per novel.

Novel URLs are ``/search/label/<label>`` and chapters come from the label
feed; post titles are bare ("Capítulo 7"), so the novel's real title,
author, cover, genres and synopsis are read from the JSON-LD ``Book``
block embedded in each chapter post. Labels that are genres, ratings,
status words or A-Z index letters are not novels. Chapter text sits in
``div.conteudo_teste`` inside the post body. Volumes come from the
``Book`` block's ``volumeNumber`` (with the thumbnail's ``Volume NN``
image name as fallback for posts without JSON-LD): each volume's cover
is its ``Book`` image. Search/browse read the warm-only on-disk catalog
(on-demand) — titling every label costs one feed per label
for a cold search.
"""

from __future__ import annotations

from html import unescape
import json
import logging
import re
from typing import Any, cast
from urllib.parse import quote, unquote

from lncrawl.core.models import Chapter, Novel, NovelStatus, SearchResult, Volume
from lncrawl.exceptions import LNException
from lncrawl.templates.blogger import (
    _MAX_PAGES,
    BloggerLabelTemplate,
    _alt_link,
    _publish_order,
)

logger = logging.getLogger(__name__)

#: post-title prefixes that are not chapters (announcements, index pages)
_SKIP_TITLE_RE = re.compile(
    r"^\s*(?:announcement|notice|index|table of contents|aviso|anúncio|índice)\b",
    re.IGNORECASE,
)
#: labels that are never novels: ratings, scores, A-Z index letters, genres
_EXCLUDED_LABEL_RE = re.compile(
    r"^(?:\d+(?:\.\d+)?|score\b.*|[a-z]|"
    r"fantasia|aventura|ação|magia|comédia|romance|shounen|shoujo|cotidiano|"
    r"drama|ecchi|adulto|harem|psicológico|isekai|militar|vida escolar|"
    r"dungeon|gender bender|horror|artes marciais|tragédia|"
    r"ficção científica|mistério|sci-fi|slice of life|culinária|demônio|"
    r"guerra|médico|vampiro|conversa|yuri|jogo)$",
    re.IGNORECASE,
)
_EXCLUDED_LABELS = {
    "projeto",
    "capítulo",
    "series",
    "ativo",
    "pausado",
    "completo",
    "cancelado",
    "novo",
    "br",
    "web novel",
    "light novel",
    "manga",
    "nsfw",
}
#: genre-list values that are the work's format, not a genre
_TYPE_LABELS = {"light novel", "web novel", "manga"}
_ADULT_LABELS = {"ecchi", "adulto", "nsfw", "adult"}
_STATUS_LABELS = {
    "completo": NovelStatus.completed.value,
    "complete": NovelStatus.completed.value,
    "completed": NovelStatus.completed.value,
    "ativo": NovelStatus.ongoing.value,
    "ongoing": NovelStatus.ongoing.value,
    "pausado": NovelStatus.hiatus.value,
    "hiatus": NovelStatus.hiatus.value,
    "cancelado": NovelStatus.cancelled.value,
}
_CHAPTER_HEAD_RE = re.compile(r"^\s*cap[ií]tulo\s+\d+", re.IGNORECASE)
#: full-content feed page size (Blogger returns fewer entries than asked)
_FEED_PAGE_SIZE = 50
#: a "Volume N" post: the volume's front matter (cover, illustrations,
#: volume synopsis), uploaded last in its batch but read first
_VOLUME_OPENER_RE = re.compile(r"^\s*volume\s+(\d+)\s*$", re.IGNORECASE)
_VOLUME_IMAGE_RE = re.compile(r"volume\s*0*(\d+)", re.IGNORECASE)
_ILLUSTRATION_RE = re.compile(r"ilustr|illustr", re.IGNORECASE)
_IMG_SRC_RE = re.compile(r"<img[^>]+src=[\"']([^\"']+)[\"']", re.IGNORECASE)


class BlogDoAmonNovelsCrawler(BloggerLabelTemplate):
    extended_features = True
    can_search = True
    base_url = [
        "https://www.blogdoamonnovels.com/",
        "https://blogdoamonnovels.com/",
    ]
    language = "pt"
    body_selector = "div.post-body div.conteudo_teste, div.conteudo_teste"
    excluded_labels = _EXCLUDED_LABELS | BloggerLabelTemplate.excluded_labels
    excluded_label_re = _EXCLUDED_LABEL_RE
    skip_title_re = _SKIP_TITLE_RE
    locked_re = re.compile(
        r"Get instant access to all chapters|This chapter is locked"
        r"|cap[ií]tulo bloqueado|conteúdo exclusivo para assinantes",
        re.IGNORECASE,
    )
    #: the template excludes the English "terms" page; this blog's terms
    #: page (slug "termos-de-servico", linked from every post) is not a
    #: novel page either, so it must not win ``novel_page_slug`` (and
    #: hence ``label_title``) for labels without a Book block
    excluded_page_re = re.compile(
        r"^(?:home|index|about|contact|privacy|disclaimer|terms|termos|faq|donat|support"
        r"|ko-?fi|patreon|raw-provider|raws?|glossary|novel-list|novels|projects|series|toc"
        r"|table-of-contents)(?:-|$)",
        re.IGNORECASE,
    )

    # -- catalog ------------------------------------------------------- #

    def _build_catalog(self) -> list[dict[str, str]]:
        """One row per kept label, titled via its posts (one feed per
        label). Raises on an implausibly small fetch so a partial scan
        is never stored."""
        labels = self.list_labels()
        if len(labels) < 5:
            raise LNException(
                f"Blog do Amon Novels catalog implausibly small: {len(labels)} labels; not stored"
            )
        rows = [
            {
                "title": self.label_title(label),
                "url": self.label_url(label),
                "label": label,
            }
            for label in labels
        ]
        if len(rows) < 5:
            raise LNException(
                f"Blog do Amon Novels catalog implausibly small: {len(rows)} novels; not stored"
            )
        return rows

    def _catalog(self, build: bool = False) -> list[dict[str, str]]:
        return self._build_catalog()

    def search(self, query: str) -> list[SearchResult]:
        """Cache only: a cold search must not fan out to one feed per label."""
        words = query.lower().split()
        if not words:
            return []
        return [
            SearchResult(title=rec["title"], url=rec["url"])
            for rec in self._catalog()
            if all(word in f"{rec.get('label', '')} {rec['title']}".lower() for word in words)
        ][:50]

    # -- JSON-LD book block -------------------------------------------- #

    def _book_from_content(self, content: str) -> dict[str, Any] | None:
        """The first JSON-LD ``Book`` object in one post's HTML, or None."""
        for script in self.raw_make_soup(content).select("script[type='application/ld+json']"):
            try:
                data = json.loads(script.get_text())
            except ValueError:
                continue
            items = data if isinstance(data, list) else [data]
            for item in items:
                if isinstance(item, dict) and item.get("@type") == "Book":
                    return item
        return None

    def _book_data(self, label: str) -> dict[str, Any] | None:
        """The JSON-LD ``Book`` object of the label's newest posts, cached
        per label in the template's post cache."""
        cache = self._cache().setdefault("book", {})
        if label in cache:
            return cast("dict[str, Any] | None", cache[label])
        found: dict[str, Any] | None = None
        for entry in self.label_posts(label):
            content = entry.get("content", {}).get("$t", "")
            if content:
                found = self._book_from_content(content)
            if found is not None:
                break
        cache[label] = found
        return found

    def label_title(self, label: str) -> str:
        book = self._book_data(label)
        name = (book or {}).get("name")
        if isinstance(name, str) and name.strip():
            return name.strip()
        return super().label_title(label)

    def parse_novel_extras(self, novel: Novel, label: str) -> None:
        book = self._book_data(label)
        if book:
            if isinstance(book.get("name"), str) and book["name"].strip():
                novel.title = book["name"].strip()
            author = book.get("author")
            if isinstance(author, dict):
                author_name = author.get("name")
            else:
                author_name = author
            if isinstance(author_name, str) and author_name.strip():
                novel.author = author_name.strip()
            image = book.get("image")
            if isinstance(image, str) and image.strip():
                novel.cover_url = self.absolute_url(image.strip())
            genres = [
                str(g).strip()
                for g in (book.get("genre") or [])
                if str(g).strip() and str(g).strip().lower() not in _TYPE_LABELS
            ]
            if genres:
                novel.tags = genres
                if any(g.lower() in _ADULT_LABELS for g in genres):
                    novel.is_adult = True
            description = book.get("description")
            if isinstance(description, str) and description.strip():
                novel.synopsis = unescape(description.strip())
            alternate = book.get("alternateName")
            if isinstance(alternate, str) and alternate.strip():
                novel.alternative_titles = [
                    name.strip() for name in alternate.split(";") if name.strip()
                ]

        terms = {
            str(cat.get("term", "")).strip().lower()
            for entry in self.label_posts(label)
            for cat in (entry.get("category") or [])
            if isinstance(cat, dict)
        }
        for term, status in _STATUS_LABELS.items():
            if term in terms:
                novel.status = status
                break
        if terms & _ADULT_LABELS:
            novel.is_adult = True

    # -- volumes ------------------------------------------------------- #

    @staticmethod
    def _int_or_none(value: Any) -> int | None:
        try:
            return int(str(value).strip())
        except (TypeError, ValueError):
            try:
                num = float(str(value).strip())
            except (TypeError, ValueError):
                return None
            return int(num) if num == int(num) else None

    @staticmethod
    def _volume_from_image(url: str) -> int | None:
        name = unquote(url.rsplit("/", 1)[-1].split("?")[0])
        match = _VOLUME_IMAGE_RE.search(name)
        return int(match.group(1)) if match else None

    def _label_entries(self, label: str) -> list[dict[str, Any]]:
        """Full-content feed walk (content carries the JSON-LD blocks),
        50 entries per page, deduped by link."""
        entries: list[dict[str, Any]] = []
        seen: set[str] = set()
        total: int | None = None
        start = 1
        for _ in range(_MAX_PAGES):
            data = self.scraper.get_json(
                f"{self.home_url}feeds/posts/default/-/{quote(label, safe='')}"
                f"?alt=json&max-results={_FEED_PAGE_SIZE}&start-index={start}"
            )
            feed = data.get("feed", {}) or {}
            if total is None:
                total = int(feed.get("openSearch$totalResults", {}).get("$t", 0) or 0)
            batch = feed.get("entry") or []
            new = 0
            for entry in batch:
                link = _alt_link(entry)
                if link and link not in seen:
                    seen.add(link)
                    entries.append(entry)
                    new += 1
            if not batch or new == 0 or (total and len(seen) >= total):
                break
            start += len(batch)
        return entries

    def _entry_volume(
        self,
        entry: dict[str, Any],
        book: dict[str, Any] | None,
        title: str,
        content: str,
    ) -> tuple[int | None, str | None]:
        """(volume number, volume-cover candidate) for one feed entry.

        The JSON-LD ``volumeNumber`` wins; posts written before the
        blocks existed fall back to a "Volume N" title, then to the
        ``Volume NN`` in their thumbnail (the volume cover) file name
        — on the sampled novel the thumbnail agreed with the JSON-LD
        on every post carrying both."""
        volume = self._int_or_none(book.get("volumeNumber")) if book else None
        if volume is None:
            match = _VOLUME_OPENER_RE.match(title)
            volume = int(match.group(1)) if match else None
        thumb = str((entry.get("media$thumbnail") or {}).get("url") or "")
        if volume is None:
            volume = self._volume_from_image(thumb)
        cover: str | None = None
        image = book.get("image") if book else None
        if isinstance(image, str) and image.strip():
            cover = image.strip()
        if cover is None and volume is not None:
            for src in _IMG_SRC_RE.findall(content):
                if self._volume_from_image(src) == volume:
                    cover = src
                    break
        if cover is None and "/s72-c/" in thumb:
            cover = thumb.replace("/s72-c/", "/s1600/", 1)
        return volume, self.absolute_url(cover) if cover else None

    @classmethod
    def _entry_kind_head(cls, book: dict[str, Any] | None, title: str) -> tuple[str | None, bool]:
        """(chapter kind, heads its volume) per the entry's own shapes:
        a "Volume N" front-matter post (illustrations + synopsis) opens
        its volume as an illustration; the series landing post (the
        Book-named post whose ``hasPart`` is number 0) opens its volume
        as a notice; an illustration-marked part stays an illustration."""
        if _VOLUME_OPENER_RE.match(title):
            return "illustration", True
        part: dict[str, Any] = {}
        book_name = ""
        if book:
            raw = book.get("hasPart")
            if isinstance(raw, list):
                raw = next((x for x in raw if isinstance(x, dict)), None)
            if isinstance(raw, dict):
                part = raw
            name = book.get("name")
            book_name = name.strip() if isinstance(name, str) else ""
        part_name = str(part.get("name") or "")
        part_number = cls._int_or_none(part.get("chapterNumber"))
        if part_number == 0 and book_name and title.strip().lower() == book_name.lower():
            return "notice", True
        if _ILLUSTRATION_RE.search(title) or _ILLUSTRATION_RE.search(part_name):
            return "illustration", part_number == 0
        return None, False

    def parse_toc(self, soup: Any, novel: Novel) -> None:
        label = self.novel_label()
        entries = self._label_entries(label)
        entries.sort(key=_publish_order)
        rows: list[dict[str, Any]] = []
        covers: dict[int, str] = {}
        seen: set[str] = set()
        for entry in entries:
            title = str(entry.get("title", {}).get("$t", "") or "").strip()
            link = _alt_link(entry)
            if not link or link in seen or self.skip_title_re.search(title):
                continue
            seen.add(link)
            content = str(entry.get("content", {}).get("$t", "") or "")
            book = self._book_from_content(content) if content else None
            volume, cover = self._entry_volume(entry, book, title, content)
            kind, head = self._entry_kind_head(book, title)
            if volume is not None and cover and volume not in covers:
                covers[volume] = cover
            rows.append(
                {
                    "title": title,
                    "url": link,
                    "volume": volume,
                    "kind": kind,
                    "head": head,
                    "idx": len(rows),
                }
            )
        if not rows:
            raise LNException(f"No posts under label {label}")
        # Posts with no volume signal anywhere would vanish from the
        # grouping; keep every flat-list URL by placing them with the
        # previous known volume in publish order (batches are uploaded
        # per volume), else the next known one, else volume 1.
        has_volumes = any(row["volume"] is not None for row in rows)
        if has_volumes:
            next_known: list[int | None] = [None] * len(rows)
            upcoming: int | None = None
            for i in range(len(rows) - 1, -1, -1):
                if rows[i]["volume"] is not None:
                    upcoming = rows[i]["volume"]
                next_known[i] = upcoming
            last: int | None = None
            for i, row in enumerate(rows):
                if row["volume"] is None:
                    row["volume"] = last if last is not None else (next_known[i] or 1)
                last = row["volume"]
        else:
            for row in rows:
                row["volume"] = 1
        rows.sort(key=lambda r: (r["volume"], 0 if r["head"] else 1, r["idx"]))
        for row in rows:
            chapter = Chapter(
                id=len(novel.chapters) + 1,
                title=row["title"],
                url=row["url"],
                volume=row["volume"],
            )
            if row["kind"]:
                chapter.update(kind=row["kind"])
            novel.chapters.append(chapter)
        if has_volumes:
            novel.volumes = [
                Volume(id=v, title=f"Volume {v}", cover_url=covers.get(v))
                for v in sorted({row["volume"] for row in rows})
            ]
        else:
            novel.volumes = [Volume(id=1)]
        novel.title = self.label_title(label)

    # -- chapter ------------------------------------------------------- #

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.raw_soup(chapter.url)
        body = soup.select_one(self.body_selector) or soup.select_one("div.post-body")
        if body is None:
            raise LNException(f"No chapter body at {chapter.url}")
        if self.locked_re and self.locked_re.search(body.get_text(" ", strip=True)):
            raise LNException(f"Locked chapter: {chapter.url}")
        for tag in body.find_all(["script", "style", "ins"]):
            tag.decompose()
        # The site heads the text with a bare "Capítulo N" <center>.
        for center in body.find_all("center"):
            if _CHAPTER_HEAD_RE.match(center.get_text(" ", strip=True)):
                center.decompose()
                break
        chapter.body = self.cleaner.extract_contents(body)
        return
