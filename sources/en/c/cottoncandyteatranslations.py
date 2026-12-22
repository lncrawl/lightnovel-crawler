"""cottoncandyteatranslations.blogspot.com (Cotton Candy Tea) — English, Blogger.

Only one label exists ("RBRP", on 10 of 58 posts), so the label catalog of
BloggerLabelTemplate cannot see the other novels. Novels are built from the
full post feed and the static pages instead, with the template's title rules:

- Index entries: static pages, posts titled "... Table of Contents" / "Index",
  and posts that link 4+ posts without a chapter title. An index groups the
  feed posts its body links to (in the index's order).
- Short works: an index titled like "Oneshots" makes each linked post its own novel.
- Other posts: grouped by title prefix (chapter marker and trailing numbers cut).
- A post that is only linked from a chapter (an info post) is not a chapter.
- Title: the first line of the index body before its "Japanese Title" / "Author" /
  "Synopsis" / "Table of Contents" line (a "Warning" line is skipped), else the
  index title, else the prefix.
- A post body with two or more "Chapter N" / "Extra N" / "Intermission N" headings
  is split into one chapter per heading. A ranged post ("Lizard 1 - 10") is not
  counted as one chapter.
"""

from __future__ import annotations

import re
from typing import Any, cast
from urllib.parse import parse_qs, quote, urlparse

from bs4 import Tag
from bs4.element import NavigableString

from lncrawl.core.models import Chapter, Novel, Volume
from lncrawl.exceptions import LNException
from lncrawl.templates.blogger import (
    _MAX_PAGES,
    BloggerLabelTemplate,
    _alt_link,
    _clean_title,
    _publish_order,
)

_CREDIT_RE = re.compile(r"^\s*(translat(ors?|ers?)|proofreader)\s*:", re.IGNORECASE)
_CHAPTER_CUT = BloggerLabelTemplate.post_title_chapter_re
# "Pushed on the Mob SS1", "Lizard 31 - 44", "Villainess 1.1 - 1.5 and 10.5": the core before trailing numbers
_TRAILING_NUM_RE = re.compile(
    r"^(.*?)(?:(?:\s*[-–,]\s*|\s+and\s+|\s+)?(?:ss)?\d+(?:\.\d+)?)+\s*$", re.IGNORECASE
)
# a chapter heading inside a body: "Chapter 4 - 1: ...", "Extra 1 - ...", "Intermission 1.1"
_HEADING_RE = re.compile(
    r"^\s*(?:chapter|extra|intermission|side story|bonus|epilogue|prologue|ss)\s*\d+(?:\.\d+)?\b",
    re.IGNORECASE,
)
_NAV_RE = re.compile(r"(?:Previous Chapter|Next Chapter|Table of Contents|\|\||\s)+", re.IGNORECASE)
_INDEX_TITLE_RE = re.compile(r"table of contents|\btoc\b|\bindex\b|chapter list", re.IGNORECASE)
_ONESHOT_RE = re.compile(r"one-?shots?\b|short (?:stories|works)\b", re.IGNORECASE)
_KEY_LINE_RE = re.compile(
    r"^(japanese title|author|artist|read the raws?|synopsis|table of contents|translator)",
    re.IGNORECASE,
)
# a labelled index line ends a multi-line author value ("Synopsis:", "Read the Raws:")
_LABEL_LINE_RE = re.compile(r"^(?:synopsis\b|[A-Za-z][\w' ]{0,30}:)", re.IGNORECASE)
_HEADING_TAGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
_SENTINEL = "\x00{}\x00"
_SENTINEL_RE = re.compile(r"\x00(\d+)\x00")


def _title_of(entry: dict[str, Any]) -> str:
    return cast(str, entry.get("title", {}).get("$t", "")).strip()


def _content_of(entry: dict[str, Any]) -> str:
    return cast(str, entry.get("content", {}).get("$t", ""))


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", text.lower())


def _core(title: str) -> str:
    """The novel name of a post title: chapter marker and trailing numbers cut."""
    text = _clean_title(_CHAPTER_CUT.sub("", title))
    m = _TRAILING_NUM_RE.match(text)
    core = _clean_title(m.group(1)) if m and m.group(1).strip() else text
    return core or title


def _chapter_like(title: str) -> bool:
    return bool(_CHAPTER_CUT.search(title) or re.search(r"\d\s*$", title.strip()))


def _links_in(content: str, by_link: dict[str, dict[str, Any]], own: str | None) -> list[str]:
    """Feed-post links (in order, unique) found in an entry's content."""
    out: list[str] = []
    for href in re.findall(r'href="([^"]+)"', content):
        if href in by_link and href != own and href not in out:
            out.append(href)
    return out


class _Novel:
    def __init__(
        self,
        key: str,
        title: str,
        members: list[dict[str, Any]],
        index: dict[str, Any] | None = None,
    ) -> None:
        self.key = key
        self.title = title
        self.members = members  # feed entries carrying chapters, in reading order
        self.index = index  # index entry (page or post) for extras; None otherwise
        self.cores: dict[str, str] = {}  # post link -> novel name


class CottonCandyCrawler(BloggerLabelTemplate):
    extended_features = True
    can_search = True
    base_url = ["https://cottoncandyteatranslations.blogspot.com/"]
    language = "en"

    def initialize(self) -> None:
        super().initialize()
        self._bodies: dict[str, str] = {}
        self._source_feed: tuple[list[dict[str, Any]], list[dict[str, Any]]] | None = None
        self._novel_map: dict[str, _Novel] | None = None

    # -- feeds and grouping ------------------------------------------- #

    def _feeds(self) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        if self._source_feed is None:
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
            pages = (
                self.scraper.get_json(
                    f"{self.home_url}feeds/pages/default?alt=json&max-results=500"
                )
                .get("feed", {})
                .get("entry")
                or []
            )
            self._source_feed = (posts, pages)
        return self._source_feed

    def _novels(self) -> dict[str, _Novel]:
        if self._novel_map is None:
            self._novel_map = self._build()
        return self._novel_map

    def _build(self) -> dict[str, _Novel]:
        posts, pages = self._feeds()
        by_link: dict[str, dict[str, Any]] = {}
        for e in posts:
            link = _alt_link(e)
            if link:
                by_link[link] = e

        # 1. index entries and the feed posts they link
        indexes: list[tuple[dict[str, Any], list[str]]] = []
        for e, is_page in [(e, True) for e in pages] + [(e, False) for e in posts]:
            title = _title_of(e)
            links = _links_in(_content_of(e), by_link, _alt_link(e))
            if not links:
                continue
            if (
                is_page
                or _INDEX_TITLE_RE.search(title)
                or (len(links) >= 4 and not _chapter_like(title))
            ):
                indexes.append((e, links))
        index_links = {_alt_link(e) for e, _ in indexes}

        # 2. novels from the indexes (a "Oneshots" index: each linked post is its own work)
        novels: dict[str, _Novel] = {}
        claimed: set[Any] = set()
        for e, links in indexes:
            if _ONESHOT_RE.search(_title_of(e)):
                for link in links:
                    if link in claimed or link in index_links:
                        continue
                    claimed.add(link)
                    key = f"post:{link}"
                    novels[key] = _Novel(
                        key, _clean_title(_title_of(by_link[link])), [by_link[link]]
                    )
                continue
            members = [
                by_link[lk]
                for lk in links
                if lk not in claimed
                and lk not in index_links
                and not self.skip_title_re.search(_title_of(by_link[lk]))
            ]
            if not members:
                continue
            claimed.update(_alt_link(m) for m in members)
            key = f"index:{_alt_link(e)}"
            novels[key] = _Novel(key, self._index_title(e, members), members, e)

        # 3. remaining posts grouped by title prefix; info posts linked from chapters are dropped
        referenced: set[Any] = set()
        for novel in novels.values():
            for m in novel.members:
                referenced.update(_links_in(_content_of(m), by_link, _alt_link(m)))
        groups: dict[str, list[dict[str, Any]]] = {}
        for link, e in by_link.items():
            if link in claimed or link in index_links or self.skip_title_re.search(_title_of(e)):
                continue
            groups.setdefault(f"prefix:{_norm(_core(_title_of(e)))}", []).append(e)
        for key, members in groups.items():
            members.sort(key=_publish_order)
            first = _title_of(members[0])
            if (
                len(members) == 1
                and not _chapter_like(first)
                and _alt_link(members[0]) in referenced
            ):
                continue
            novels[key] = _Novel(key, _core(first), members)

        for novel in novels.values():
            novel.cores = {cast(str, _alt_link(m)): _core(_title_of(m)) for m in novel.members}
        return novels

    def _index_title(self, entry: dict[str, Any], members: list[dict[str, Any]]) -> str:
        """Novel title: the index body's title line, else the index title, else the prefix."""
        return (
            self._body_title(_content_of(entry))
            or self._clean_page_title(_title_of(entry))
            or _core(_title_of(members[0]))
        )

    def _body_title(self, content: str) -> str:
        """The line before an index body's first key line ("Japanese Title:", "Author:",
        "Table of Contents:"...), skipping a "Warning" notice. Only read when the key
        line is among the first three lines."""
        lines = [
            x.strip()
            for x in self.raw_make_soup(content).get_text("\n", strip=True).split("\n")
            if x.strip()
        ]
        found = ""
        for line in lines[:3]:
            if _KEY_LINE_RE.match(line):
                return found if len(found) <= 160 else ""
            if re.match(r"^warning", line, re.IGNORECASE):
                continue
            found = line
        return ""

    # -- catalog ------------------------------------------------------ #

    def list_labels(self) -> list[str]:
        novels = sorted(self._novels().values(), key=lambda n: _publish_order(n.members[0]))
        return [n.key for n in novels]

    def label_title(self, label: str) -> str:
        novel = self._novels().get(label)
        return novel.title if novel else label

    def label_url(self, label: str) -> str:
        return f"{self.home_url}search?q={quote(label, safe='')}"

    def novel_label(self, url: str = "") -> str:
        target = url or self.novel_url
        key = parse_qs(urlparse(target).query).get("q", [""])[0]
        if key not in self._novels():
            raise LNException(f"Unknown novel in {target}")
        return key

    # -- novel -------------------------------------------------------- #

    def _split_body(self, content: str) -> list[tuple[str, str]] | None:
        """(heading, html) per chapter heading, when a body has two or more."""
        root = self.raw_make_soup(content)
        heads = [
            t for t in root.find_all(string=True) if _HEADING_RE.match(t) and len(t.strip()) <= 160
        ]
        if len(heads) < 2:
            return None
        titles: list[Any] = []
        for i, node in enumerate(heads):
            titles.append(re.sub(r"\s+", " ", str(node)).strip())
            node.replace_with(NavigableString(_SENTINEL.format(i)))
        parts = _SENTINEL_RE.split(root.decode_contents())
        chunks = {int(parts[k]): parts[k + 1] for k in range(1, len(parts), 2)}
        chunks[0] = parts[0] + chunks.get(0, "")
        out: list[Any] = []
        for i, title in enumerate(titles):
            html = chunks.get(i, "")
            if self.raw_make_soup(html).get_text(strip=True):
                out.append((title, html))
        return out or None

    def _chapter_title(self, post_title: str, core: str) -> str:
        rest = re.sub(
            rf"^\s*{re.escape(core)}\s*[-–—:|~]*\s*",
            "",
            post_title,
            flags=re.IGNORECASE,
        )
        rest = _clean_title(rest)
        if not rest:
            return post_title
        if re.fullmatch(r"[\d.\s\-–and]+", rest):
            return f"Chapter {rest}"
        return rest

    def parse_toc(self, soup: Any, novel: Novel) -> None:
        key = self.novel_label()
        record = self._novels()[key]
        novel.title = record.title
        for entry in record.members:
            link = _alt_link(entry)
            post_title = _title_of(entry)
            content = _content_of(entry)
            parts = self._split_body(content)
            if parts is None:
                parts = [
                    (
                        self._chapter_title(
                            post_title,
                            str(record.cores.get(cast(str, link), post_title) or ""),
                        ),
                        content,
                    )
                ]
            for k, (heading, html) in enumerate(parts, 1):
                url = link if len(parts) == 1 else f"{link}#ch{k}"
                self._bodies[cast(str, url)] = html
                novel.chapters.append(
                    Chapter(
                        id=len(novel.chapters) + 1,
                        title=heading,
                        url=cast(str, url),
                        volume=1,
                    )
                )
        if not novel.chapters:
            raise LNException(f"No posts for {novel.title}")
        novel.volumes = [Volume(id=1)]

    def parse_novel_extras(self, novel: Novel, label: str) -> None:
        """Author, Japanese title, synopsis, cover and adult flag from the index body."""
        record = self._novels().get(label)
        if record is None or record.index is None:
            return
        root = self.raw_make_soup(_content_of(record.index))
        lines = [s for s in (x.strip() for x in root.get_text("\n", strip=True).split("\n")) if s]
        novel.is_adult = any("mature content" in line.lower() for line in lines)
        img = root.find("img")
        if img:
            novel.cover_url = self.image_url(img)
        for i, line in enumerate(lines):
            if line.lower().startswith("japanese title"):
                jp = (line.split(":", 1)[1].strip() if ":" in line else "") or (
                    lines[i + 1] if i + 1 < len(lines) else ""
                )
                if jp:
                    novel.alternative_titles = [jp]
            if line.lower().startswith("author:") or line == "Author":
                # the value follows the colon or sits on the next line; a name split over
                # lines ("Yuuki (" / "悠樹" / ")") is joined until its brackets close
                name = line.split(":", 1)[1].strip() if ":" in line else ""
                j = i + 1
                if not name and j < len(lines) and not _LABEL_LINE_RE.match(lines[j]):
                    name, j = lines[j], j + 1
                # at most 2 extra lines, 80 chars, never onto a labelled line; if the
                # brackets still do not close, only the first line is kept
                first, extra = name, 0
                while (
                    name.count("(") > name.count(")")
                    and j < len(lines)
                    and extra < 2
                    and not _LABEL_LINE_RE.match(lines[j])
                    and len(f"{name} {lines[j]}") <= 80
                ):
                    name, j, extra = f"{name} {lines[j]}", j + 1, extra + 1
                if name.count("(") > name.count(")"):
                    name = first
                if name:
                    novel.author = re.sub(r"\(\s*", "(", re.sub(r"\s*\)", ")", name))
        start = next(
            (i + 1 for i, line in enumerate(lines) if re.match(r"^Synopsis:?", line)), None
        )
        if start is not None:
            para: list[Any] = []
            for line in lines[start:]:
                if re.match(r"^(Table of Contents|Chapter\s*\d)", line, re.IGNORECASE):
                    break
                if line.strip() != "(from Novelupdates)":
                    para.append(line)
            novel.synopsis = "\n".join(para)

    def download_chapter(self, chapter: Chapter) -> None:
        body = self._bodies.get(chapter.url, "")
        if not body:
            raise LNException(f"No stored body for {chapter.url}")
        root = self.raw_make_soup(body)
        if self.locked_re and self.locked_re.search(root.get_text(" ", strip=True)):
            raise LNException(f"Locked chapter (early access): {chapter.url}")
        for block in root.find_all(["p", "h1", "h2", "h3", "h4", "h5", "h6"]):
            if _CREDIT_RE.match(block.get_text(" ", strip=True)):
                block.decompose()
        # the novel title repeated as the first line of a chapter body
        title_key = _norm(getattr(self, "_novel_title", "") or "")
        for block in root.find_all(["p", "h1", "h2", "h3"])[:2]:
            if title_key and _norm(block.get_text(" ", strip=True)) == title_key:
                block.decompose()
        # the chapter heading repeated as the first block ("Chapter 4 - 1: The ..." under the
        # title "Chapter 4 - 1"): only the first non-empty block, a heading that starts with the
        # chapter title and has no digit right after it
        lead = next(
            (
                t
                for t in root.find_all(["h1", "h2", "h3", "h4", "h5", "h6", "p"])
                if t.get_text(" ", strip=True) or t.find("img")
            ),
            None,
        )
        tkey = _norm(chapter.title or "")
        if isinstance(lead, Tag) and tkey:
            text = lead.get_text(" ", strip=True)
            key = _norm(text)
            if (
                key.startswith(tkey)
                and len(text) <= 160
                and not key[len(tkey) :][:1].isdigit()
                and (lead.name in _HEADING_TAGS or _HEADING_RE.match(text))
            ):
                lead.decompose()
        for node in root.find_all(string=True):
            if not _NAV_RE.fullmatch(node.strip()):
                continue
            parent = getattr(node, "parent", None)
            if parent is None:  # already inside a decomposed block
                continue
            if parent is not root and _NAV_RE.fullmatch(parent.get_text(" ", strip=True) or ""):
                parent.decompose()
            else:
                node.extract()
        chapter.body = self.cleaner.extract_contents(root)
        return
