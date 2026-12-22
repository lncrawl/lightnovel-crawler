"""www.diakotranslation.xyz (Diako Translation) — English, Blogger, no labels.

Novels come from the posts. A post belongs to the novel page its body links to
(static-pages feed); a post with no page link belongs to the novel named before
its " - " separator, and to that page when a post of the same name links to one.
Posts with neither are not assigned. Novels are the groups with a chapter. The
NSFW stories page sets ``is_adult``. Chapters are sorted by chapter number, then
part, then publish date. Of posts with the same chapter number and part, only the
newest is kept (an older translation of the same chapter). Bodies come from the feed content.
"""

from __future__ import annotations

from collections import Counter, defaultdict
import logging
import re
from typing import Any, cast
from urllib.parse import parse_qs, quote, unquote, urlparse

from lncrawl.core.models import Chapter, Novel, Volume
from lncrawl.exceptions import LNException
from lncrawl.templates.blogger import (
    _PAGE_LINK,
    BloggerLabelTemplate,
    _alt_link,
    _clean_title,
)

logger = logging.getLogger(__name__)

_MAX_PAGES = 40
_NSFW_PAGE = "https://www.diakotranslation.xyz/p/nsfw-stories.html"
#: a prefix that names a chapter, prologue, epilogue or volume, not a novel
_NOT_SERIES = re.compile(
    r"^\W*(?:chapter|ch\.?|episode|prologue|epilogue|afterword|volume|vol\.?|book|part"
    r"|special episode|short story)\b",
    re.IGNORECASE,
)
_STOP = re.compile(
    r"^(Table of Contents|Tables of Contents|Chapter\s*\d|Illustrator|Original Work|Synopsis\b)",
    re.IGNORECASE,
)
_NAV = re.compile(
    r"^(?=.*\b(?:Prev(?:ious)?|Next|TOC|Index|Contents)\b)"
    r"(?:(?:Prev(?:ious)?|Next|TOC|ToC|Table of Contents|Index|Contents|[|·•/>«»←→])\s*)+$",
    re.IGNORECASE,
)
_SKIP = re.compile(r"^(https?://|ncode\.|novel18\.|kakuyomu\.|www\.)|[぀-ヿ一-鿿]", re.IGNORECASE)


def _norm(text: str) -> str:
    return re.sub(r"\W+", " ", text).strip().lower()


def _lines(node: Any) -> list[str]:
    return [
        s
        for s in (
            x.replace("\u200b", "").strip() for x in node.get_text("\n", strip=True).split("\n")
        )
        if s
    ]


def _prefix(title: str) -> str:
    """The novel named before " - " in a post title, or "" (no separator or a chapter marker)."""
    series, sep, part = title.partition(" - ")
    series = _clean_title(series)
    if not sep or not part.strip() or not series or _NOT_SERIES.search(series):
        return ""
    return series


def _order(title: str) -> float:
    """Chapter number from the title. Prologue first, other unnumbered posts next,
    epilogues and finales last."""
    m = re.search(r"\b(?:chapter|ch\.?|episode|ep\.?)\s*(\d+(?:\.\d+)?)", title, re.IGNORECASE)
    if m and not re.search(r"\b(?:epilogue|afterword)\b", title, re.IGNORECASE):
        return float(m.group(1))
    if re.search(
        r"\b(?:epilogue|afterword|final chapter|finale)\b|-\s*end$",
        title,
        re.IGNORECASE,
    ):
        return float("inf")
    if re.search(r"\bprologue\b", title, re.IGNORECASE):
        return 0.0
    return 0.5


_QUAL = re.compile(r"\b(part\s*\d+|side\s+story|special\s+episode|bonus|extra)\b", re.IGNORECASE)


def _slot(title: str) -> Any:
    """(chapter number, qualifiers) of a numbered chapter post, else None. Qualifiers are the
    part / special / side-story words in the title, so "Special Episode 1" is not chapter 1."""
    m = re.search(r"\b(?:chapter|ch\.?|episode|ep\.?)\s*(\d+(?:\.\d+)?)", title, re.IGNORECASE)
    if not m or re.search(r"\b(?:epilogue|afterword)\b", title, re.IGNORECASE):
        return None
    return float(m.group(1)), tuple(sorted({_norm(q) for q in _QUAL.findall(title)}))


def _part(title: str) -> int:
    """The part number right after the chapter number ("Chapter 12 Part 2"), else 0."""
    slot = _slot(title)
    parts = [q for q in (slot[1] if slot else ()) if q.startswith("part")]
    return int(re.sub(r"\D", "", parts[0])) if parts else 0


class DiakoCrawler(BloggerLabelTemplate):
    extended_features = True
    can_search = True
    base_url = ["https://www.diakotranslation.xyz/"]
    language = "en"

    def initialize(self) -> None:
        super().initialize()
        self._bodies: dict[str, str] = {}

    def _source_feed(self) -> list[dict[str, Any]]:
        """Every post of the site, with content (read once per cache lifetime)."""
        cache = self._cache()
        if "feed" not in cache:
            posts: list[dict[str, Any]] = []
            start = 1
            for _ in range(_MAX_PAGES):
                feed = self.scraper.get_json(
                    f"{self.home_url}feeds/posts/default?alt=json&max-results=150&start-index={start}"
                ).get("feed", {})
                batch = feed.get("entry") or []
                posts.extend(batch)
                total = int(feed.get("openSearch$totalResults", {}).get("$t", 0) or 0)
                start += len(batch)
                if not batch or start > total:
                    break
            cache["feed"] = posts
        return cast(list[dict[str, Any]], cache["feed"])

    def _nsfw_slugs(self) -> set[Any]:
        soup = self.raw_soup(_NSFW_PAGE)
        body = soup.select_one(".post-body") or soup
        return {s for a in body.select("a[href]") for s in _PAGE_LINK.findall(str(a["href"]))}

    def _groups(self) -> dict[str, dict[str, Any]]:
        """Novel key -> {title, url, slug, adult, chapters: [(title, link, body)]}, by title."""
        cache = self._cache()
        if "groups" in cache:
            return cast(dict[str, dict[str, Any]], cache["groups"])
        pages = self.pages()
        page_ok = {s for s in pages if not self.excluded_page_re.search(s[:-5])}
        page_by_title = {_norm(self._clean_page_title(pages[s])): s for s in page_ok}
        rows: list[Any] = []
        for e in self._source_feed():
            title = e.get("title", {}).get("$t", "").strip()
            link = _alt_link(e)
            if not link or self.skip_title_re.search(title):
                continue
            body = e.get("content", {}).get("$t", "")
            links = Counter(s for s in _PAGE_LINK.findall(body) if s in page_ok)
            slug = links.most_common(1)[0][0] if links else None
            rows.append(
                (
                    slug,
                    _prefix(title),
                    title,
                    link,
                    e.get("published", {}).get("$t", ""),
                    body,
                )
            )
        # a prefix that a linked post names belongs to that post's page
        votes: dict[str, Counter[Any]] = defaultdict(Counter)
        for slug, prefix, *_ in rows:
            if slug and prefix:
                votes[_norm(prefix)][slug] += 1
        groups: dict[str, dict[str, Any]] = {}
        for slug, prefix, title, link, published, body in rows:
            pk = _norm(prefix)
            owner = slug or (
                votes[pk].most_common(1)[0][0] if pk in votes else page_by_title.get(pk)
            )
            if owner:
                key = "p:" + owner
            elif pk:
                key = "t:" + pk
            else:
                continue
            g = groups.setdefault(key, {"slug": owner, "names": Counter(), "rows": []})
            if prefix:
                g["names"][prefix] += 1
            g["rows"].append((title, link, published, body))
        adult_slugs = self._nsfw_slugs()
        out: dict[str, dict[str, Any]] = {}
        for key, g in groups.items():
            slug = g["slug"]
            if slug:
                title = (
                    self._clean_page_title(pages[slug])
                    or (g["names"].most_common(1) or [(slug,)])[0][0]
                )
                url = f"{self.home_url}p/{slug}"
            else:
                title = g["names"].most_common(1)[0][0]
                url = f"{self.home_url}search?q={quote(title)}"
            # the newest post wins among numbered posts with the same chapter number and qualifiers
            newest, slots = [], set()
            for row in sorted(g["rows"], key=lambda r: r[2], reverse=True):
                slot = _slot(row[0])
                if slot is not None and slot in slots:
                    continue
                if slot is not None:
                    slots.add(slot)
                newest.append(row)
            if len(newest) < len(g["rows"]):
                logger.debug(
                    "Dropped %d superseded post(s) of %s",
                    len(g["rows"]) - len(newest),
                    title,
                )
            chapters, seen = [], set()
            for t, link, _, body in sorted(newest, key=lambda r: (_order(r[0]), _part(r[0]), r[2])):
                if link not in seen:
                    seen.add(link)
                    chapters.append((t, link, body))
            out[key] = {
                "title": title,
                "url": url,
                "slug": slug,
                "adult": bool(slug) and slug in adult_slugs,
                "chapters": chapters,
            }
        result = dict(sorted(out.items(), key=lambda kv: kv[1]["title"].lower()))
        cache["groups"] = result
        return result

    # -- catalog ------------------------------------------------------- #

    def list_labels(self) -> list[str]:
        return list(self._groups())

    def label_title(self, label: str) -> str:
        return cast(str, self._groups()[label]["title"])

    def label_url(self, label: str) -> str:
        return cast(str, self._groups()[label]["url"])

    # -- novel --------------------------------------------------------- #

    def novel_label(self, url: str = "") -> str:
        target = url or self.novel_url
        m = re.search(r"/p/([^?#]+)", target)
        if m:
            return "p:" + unquote(m.group(1))
        q = parse_qs(urlparse(target).query).get("q", [""])[0]
        if not q:
            raise LNException(f"Expected a novel page or search?q= URL: {target}")
        return "t:" + _norm(q)

    def parse_novel_extras(self, novel: Novel, label: str) -> None:
        slug = self._groups()[label]["slug"]
        body = (
            self.raw_soup(f"{self.home_url}p/{slug}").select_one("div.post-body") if slug else None
        )
        if body is None:
            return
        lines = _lines(body)
        img = body.find("img")
        if img:
            novel.cover_url = self.image_url(img)
        start = None
        label_node = body.find(string=re.compile(r"^\s*Author:?\s*$"))
        author_p = label_node.find_parent("p") if label_node else None
        for i, line in enumerate(lines):
            m = re.match(r"^Author:\s*(\S.*)$", line)
            if m:
                name, start = m.group(1).strip(), i + 1
            elif re.match(r"^Author:?$", line) and i + 1 < len(lines):
                # the name can wrap onto more lines of the same <p> ("Hatsune" / "no Uta")
                block = _lines(author_p) if author_p is not None else []
                if len(block) < 2 or lines[i : i + len(block)] != block:
                    block = lines[i : i + 2]
                name, start = " ".join(block[1:]), i + len(block)
            else:
                continue
            if start < len(lines) and lines[start].startswith("(") and lines[start].endswith(")"):
                name, start = f"{name} {lines[start]}", start + 1
            novel.author = name
            break
        if start is None:
            return
        if start < len(lines) and lines[start].lower().rstrip(":") == "synopsis":
            start += 1
        para: list[Any] = []
        for line in lines[start:]:
            if _STOP.match(line):
                break
            if not _SKIP.search(line):
                para.append(line)
        novel.synopsis = "\n".join(para)

    def parse_toc(self, soup: Any, novel: Novel) -> None:
        key = self.novel_label()
        group = self._groups().get(key)
        if group is None:
            raise LNException(f"Not a novel of this site: {self.novel_url}")
        novel.title = group["title"]
        novel.is_adult = group["adult"]
        for title, link, body in group["chapters"]:
            self._bodies[link] = body
            novel.chapters.append(
                Chapter(id=len(novel.chapters) + 1, title=title, url=link, volume=1)
            )
        if not novel.chapters:
            raise LNException(f"No posts for {novel.title}")
        novel.volumes = [Volume(id=1)]

    def download_chapter(self, chapter: Chapter) -> None:
        body = self.raw_make_soup(self._bodies.get(chapter.url, "")).body
        if body is None:
            raise LNException(f"No chapter body in the feed: {chapter.url}")
        if self.locked_re and self.locked_re.search(body.get_text(" ", strip=True)):
            raise LNException(f"Locked chapter (early access): {chapter.url}")
        for el in body.find_all(["p", "div"]):
            if _NAV.match(el.get_text(" ", strip=True)):
                el.decompose()
        chapter.body = self.cleaner.extract_contents(body)
        return
