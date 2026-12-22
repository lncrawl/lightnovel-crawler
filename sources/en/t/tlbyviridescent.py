"""tlbyviridescent.blogspot.com (viridescent): English fan translations on Blogger.

Catalog route: ``BloggerLabelTemplate`` labels, but the seven labels are
opaque codes ("MSH", ...), so a code gets its novel page by reverse-mapping:
one walk of the summary feed gives every post's label, and each novel page
of the static-pages feed links its chapters from its table of contents, so
the page whose TOC paths overlap a label's post paths most is that label's
novel (the torablue/hvb25 mechanism, no code-to-title table). Novel URLs
stay the template's ``/search/label/<code>``.

§0 re-check (feeds, all 67 posts): every on-site post is complete free text
(900+ words, the shortest included), no locked stubs. Later chapters of
several novels continue off-site (Ko-fi advanced chapters, or another host
linked from the novel page) and are simply missing here -- missing chapters
are not locked chapters, so the on-site novels are included with an honest
gap at the tail. A future post whose body is only a Ko-fi/early-access
promo raises ``LNException`` at body time; promo leaves on otherwise full
chapters are dropped as chrome. Oldest posts and novel pages carry
first-person translator notes ("I translated the first 3 chapters...";
closing notes thank readers for support) and no MTL disclosure
anywhere, so the catalog is human-translated. No translator is named on
any page or post (the feed author is "Unknown"), so ``translators`` stays
empty. The SMHG-style anti-repost watermark paragraph ("make sure you are
reading this from my website ... not somewhere else where it got reposted")
is dropped from bodies.

Novel pages: the title comes from the pages feed (leading "[GL] [R19]"
bracket tags stripped -- R19 sets ``is_adult``), the Korean subtitle after
the dash becomes an alternative title, the ``Author:`` line gives the
author, and the synopsis is the prose after it, stopping at a hashtag line
(the hashtags become tags), the TOC numbers, or a Ko-fi promo line. A page
whose TOC ends "(END)" is completed, otherwise the status stays unknown
(the site has no status field). The first image on the page is the cover.

Chapter titles: a leading code token is stripped generically -- the novel's
own label before a number ("MSH 2" -> "2"), or any all-caps code before a
chapter keyword. Prologue/epilogue kinds come from the title; side-story
kinds from the novel page's TOC anchor text ("Side Story 3" heading a post
titled "1. ..."). Bodies drop the trailing nav leaf ("discord // series
info // previous // next", "novel info // next chapter", "next (free) /
next (advanced)" variants); translator notes in the body are kept.
"""

from __future__ import annotations

import logging
import re
from typing import Any, cast
from urllib.parse import urlparse

from bs4.element import NavigableString

from lncrawl.core.models import Chapter, Novel, NovelStatus
from lncrawl.exceptions import LNException
from lncrawl.templates.blogger import BloggerLabelTemplate, _alt_link

logger = logging.getLogger(__name__)

_FEED_PAGE_SIZE = 150
_MAX_FEED_PAGES = 40

#: all-caps code before a chapter keyword ("ROS Chapter 49 - ...")
_CODE_PREFIX_RE = re.compile(
    r"^\s*[A-Z]{2,6}(?:\s+|\s*[-–—:]\s*)"
    r"(?=(?i:chapter|chap\.?|ch\.?|episode|ep\.?|prologue|epilogue|epilog)\b)"
)
_PROLOGUE_RE = re.compile(r"^\s*prologue\b", re.IGNORECASE)
_EPILOGUE_RE = re.compile(r"^\s*epilogue\b", re.IGNORECASE)
_SIDE_RE = re.compile(r"^\s*side stor(?:y|ies)\b", re.IGNORECASE)
#: a leaf holding nothing but chapter navigation ("discord // series info // next")
_NAV_WORD = (
    r"(?:discord(?: server)?|series info|novel info|prev(?:ious)?(?: chapter)?"
    r"|next(?: chapter)?(?:\s*\((?:free|advanced)\))?|home|toc|table of contents)"
)
_NAV_RE = re.compile(rf"{_NAV_WORD}(?:[\s/|:]+{_NAV_WORD})*[\s/|:]*", re.IGNORECASE)
#: anti-repost watermark paragraph ("reading this from my website ... not
#: somewhere else where it got reposted without my permission")
_WATERMARK_RE = re.compile(
    r"reading this from my website|reposted without my permission", re.IGNORECASE
)
#: Ko-fi / early-access promo: a stub body is locked, a promo leaf is chrome
_PROMO_RE = re.compile(
    r"ko-?fi\.com|support (?:me|us) on ko-?fi|get access to (?:not-yet-published|"
    r"advanced|early[\s-]?access)|advanced chapters? (?:are|available|on)\b"
    r"|(?:early[\s-]?access|advanced[\s-]?chapter) (?:membership|tier|on ko-?fi)",
    re.IGNORECASE,
)
#: a table-of-contents line ("01 // 02 // ...", "Free Chapters:", "Volume 1 (END)")
_TOC_LINE_RE = re.compile(
    r"^free chapters\s*:?$|^volume\s+\d+\s*\(end\)$"
    r"|^(?:\d{2,4}|prologue|epilogue|side stor(?:y|ies)|chapter)\s*//"
    r"|//\s*(?:\d{2,4}|epilogue|side stor)",
    re.IGNORECASE,
)
_HASHTAG_RE = re.compile(r"#([^\s#]+)")
_BRACKET_TAG_RE = re.compile(r"^\s*((?:\[[^\]]+\]\s*)+)(.*)$")


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").replace("\xa0", " ")).strip()


def _path(url: str | None) -> str:
    return urlparse(url).path if url else ""


def _entry_title(entry: dict[str, Any]) -> str:
    return str((entry.get("title") or {}).get("$t", "") or "").strip()


def _entry_categories(entry: dict[str, Any]) -> list[str]:
    out: list[str] = []
    for cat in entry.get("category") or []:
        if isinstance(cat, dict):
            term = str(cat.get("term") or "").strip()
            if term:
                out.append(term)
    return out


def _clean_page_title(title: str) -> tuple[str, list[str]]:
    """Feed title without leading "[GL] [R19]" bracket tags; returns the
    cleaned title and the bracket tokens."""
    text = _clean(title)
    m = _BRACKET_TAG_RE.match(text)
    if not m:
        return text.strip(" -–—:|"), []
    tokens = re.findall(r"\[([^\]]+)\]", m.group(1))
    return _clean(m.group(2)).strip(" -–—:|"), tokens


class TlbyviridescentCrawler(BloggerLabelTemplate):
    extended_features = True
    can_search = True
    base_url = ["https://tlbyviridescent.blogspot.com/"]
    language = "en"
    locked_re = re.compile(
        r"Get instant access to all chapters|This chapter is locked"
        r"|chapter is locked|locked chapter|unlock (?:this|the) chapter"
        r"|buy access to this (?:chapter|content)|insufficient coins?",
        re.IGNORECASE,
    )

    # -- feed walks ---------------------------------------------------- #

    def _all_entries(self) -> list[dict[str, Any]]:
        """One walk of the summary feed (all posts, newest first). Raises
        on an incomplete walk so a partial mapping is never treated as whole."""
        cache = self._cache().setdefault("all_entries", None)
        if cache is not None:
            return cast(list[dict[str, Any]], cache)
        entries: list[dict[str, Any]] = []
        seen: set[str] = set()
        total = 0
        start = 1
        for _ in range(_MAX_FEED_PAGES):
            data = self.scraper.get_json(
                f"{self.home_url}feeds/posts/summary"
                f"?alt=json&max-results={_FEED_PAGE_SIZE}&start-index={start}"
            )
            feed = data.get("feed", {}) or {}
            if not total:
                total = int(feed.get("openSearch$totalResults", {}).get("$t", 0) or 0)
            batch = feed.get("entry") or []
            new = 0
            for entry in batch:
                link = _alt_link(entry)
                if link and link not in seen:
                    seen.add(link)
                    entries.append(entry)
                    new += 1
            start += len(batch)
            if not batch or new == 0 or (total and len(seen) >= total):
                break
        else:
            raise LNException("Tlbyviridescent post walk stopped early; incomplete")
        if total and len(entries) < total:
            raise LNException(
                f"Tlbyviridescent post walk incomplete: {len(entries)} of {total} posts"
            )
        self._cache()["all_entries"] = entries
        return entries

    def _label_entries(self, label: str) -> list[dict[str, Any]]:
        return [e for e in self._all_entries() if label in _entry_categories(e)]

    def pages(self) -> dict[str, str]:
        """Static pages feed: slug -> title, keeping each page's content and
        linked paths alongside for the TOC-overlap mapping."""
        cache = self._cache()
        if cache["pages"] is None:
            data = self.scraper.get_json(
                f"{self.home_url}feeds/pages/default?alt=json&max-results=500"
            )
            titles: dict[str, str] = {}
            contents: dict[str, str] = {}
            paths: dict[str, set[str]] = {}
            for e in data.get("feed", {}).get("entry") or []:
                link = _alt_link(e) or ""
                if "/p/" not in link:
                    continue
                slug = link.rsplit("/p/", 1)[-1]
                titles[slug] = e.get("title", {}).get("$t", "").strip()
                content = str((e.get("content") or {}).get("$t", "") or "")
                contents[slug] = content
                soup = self.raw_make_soup(content)
                paths[slug] = {
                    urlparse(str(a["href"])).path
                    for a in soup.select("a[href]")
                    if str(a["href"]).startswith("http")
                }
            cache["pages"] = titles
            cache["page_content"] = contents
            cache["page_paths"] = paths
        return cast(dict[str, str], cache["pages"])

    # -- code label -> novel page (TOC overlap) ------------------------ #

    def _novel_page(self, label: str) -> tuple[str | None, str | None]:
        """(slug, content) of the novel page whose table of contents links
        most of this label's posts (paths compared, host alias agnostic)."""
        cache = self._cache().setdefault("label_pages", {})
        if label in cache:
            cached: tuple[str | None, str | None] = cache[label]
            return cached
        self.pages()
        page_paths = cast(dict[str, set[str]], self._cache().get("page_paths") or {})
        contents = cast(dict[str, str], self._cache().get("page_content") or {})
        own = {_path(_alt_link(e)) for e in self._label_entries(label)}
        best_slug: str | None = None
        best_overlap = 0
        for slug, linked in page_paths.items():
            overlap = len(own & linked)
            if overlap > best_overlap:
                best_slug, best_overlap = slug, overlap
        result: tuple[str | None, str | None] = (
            (best_slug, contents.get(best_slug)) if best_slug is not None else (None, None)
        )
        cache[label] = result
        return result

    def label_title(self, label: str) -> str:
        titles = self._cache()["titles"]
        if label in titles:
            return cast(str, titles[label])
        slug, _content = self._novel_page(label)
        title = ""
        if slug:
            title, _tokens = _clean_page_title(self.pages().get(slug, ""))
        if not title:
            logger.warning("No novel page for label %s; using the label", label)
            title = label
        titles[label] = title
        return title

    # -- novel --------------------------------------------------------- #

    def parse_novel_extras(self, novel: Novel, label: str) -> None:
        _slug, content = self._novel_page(label)
        toc_kinds: dict[str, str] = {}
        if content:
            soup = self.raw_make_soup(content)
            for a in soup.select("a[href]"):
                href = str(a["href"])
                if not href.startswith("http"):
                    continue
                anchor = _clean(a.get_text(" ", strip=True))
                if _SIDE_RE.match(anchor):
                    toc_kinds[_path(href)] = "side"
                elif _EPILOGUE_RE.match(anchor):
                    toc_kinds[_path(href)] = "epilogue"

        code_re = re.compile(rf"^\s*{re.escape(label)}\s+(?=\d)", re.IGNORECASE)
        for chapter in novel.chapters:
            title = code_re.sub("", chapter.title or "")
            title = _CODE_PREFIX_RE.sub("", title)
            chapter.title = _clean(title).strip(" -–—:|")
            if _PROLOGUE_RE.match(chapter.title):
                chapter.update(kind="prologue")
            elif _EPILOGUE_RE.match(chapter.title):
                chapter.update(kind="epilogue")
            if _path(chapter.url) in toc_kinds:
                chapter.update(kind=toc_kinds[_path(chapter.url)])

        novel.status = NovelStatus.unknown.value
        if not content:
            logger.warning("No novel page for label %s; extras unavailable", label)
            return
        self._parse_novel_page(novel, label, content)

    def _parse_novel_page(self, novel: Novel, label: str, content: str) -> None:
        soup = self.raw_make_soup(content)

        img = soup.find("img")
        if img is not None:
            cover = self.image_url(img)
            if cover:
                novel.cover_url = cover

        _slug, _c = self._novel_page(label)
        title, bracket_tokens = _clean_page_title(self.pages().get(_slug or "", ""))
        if title:
            novel.title = title
        tags: list[str] = []
        for token in bracket_tokens:
            if token.strip().upper() == "R19":
                novel.is_adult = True
            elif token.strip():
                tags.append(token.strip())

        alt_titles: list[str] = []
        synopsis: list[str] = []
        seen_author = False
        stopped = False

        blocks = self._text_blocks(soup)
        for tag, text in blocks:
            if stopped:
                break
            if text.startswith("Author:"):
                value = text[len("Author:") :].strip(" -–—:|")
                if value and not novel.author:
                    novel.author = value
                seen_author = True
                continue
            if tag in {"h1", "h2", "h3"}:
                if not text or text.startswith("!"):
                    continue
                bracketed = _BRACKET_TAG_RE.match(text)
                if bracketed:
                    for token in re.findall(r"\[([^\]]+)\]", bracketed.group(1)):
                        if token.strip().upper() == "R19":
                            novel.is_adult = True
                        elif token.strip() and token.strip() not in tags:
                            tags.append(token.strip())
                    text = _clean(bracketed.group(2))
                if " – " in text:
                    left, right = (_clean(p) for p in text.split(" – ", 1))
                    left_title, _t = _clean_page_title(left)
                    for cand in (right, left_title):
                        if cand and cand != title and cand not in alt_titles:
                            alt_titles.append(cand)
                continue
            if not seen_author:
                continue
            if _TOC_LINE_RE.search(text):
                stopped = True
                continue
            if _PROMO_RE.search(text) and len(text) <= 500:
                continue
            hashtags = _HASHTAG_RE.findall(text)
            if hashtags:
                for tok in hashtags:
                    cleaned = tok.strip(".,;:!?()[]")
                    if cleaned and cleaned not in tags:
                        tags.append(cleaned)
                text = _clean(text.split("#", 1)[0])
                if text:
                    synopsis.append(text)
                stopped = True
                continue
            if text:
                synopsis.append(text)

        if alt_titles:
            novel.alternative_titles = alt_titles
        if tags:
            novel.tags = tags
        if synopsis:
            novel.synopsis = "\n\n".join(synopsis)
        full_text = _clean(soup.get_text(" ", strip=True))
        if full_text.endswith("(END)"):
            novel.status = NovelStatus.completed.value

    def _text_blocks(self, soup: Any) -> list[tuple[str, str]]:
        """Leaf text blocks in document order: strings grouped by their
        nearest heading/paragraph/div ancestor, <br> starts a new block,
        blank lines inside one node start a new block."""
        blocks: list[tuple[str, str]] = []
        buf_tag = ""
        buf_parent: Any = None
        buf_parts: list[str] = []

        def flush() -> None:
            nonlocal buf_tag, buf_parent, buf_parts
            raw = " ".join(buf_parts)
            for chunk in re.split(r"\n\s*\n", raw):
                text = _clean(chunk)
                if text:
                    blocks.append((buf_tag or "text", text))
            buf_tag, buf_parent, buf_parts = "", None, []

        for node in soup.descendants:
            if isinstance(node, NavigableString):
                if not str(node).strip():
                    continue
                parent = node.parent
                while parent is not None and parent.name not in {
                    "h1",
                    "h2",
                    "h3",
                    "p",
                    "div",
                    "script",
                    "style",
                }:
                    parent = parent.parent
                if parent is not None and parent.name in {"script", "style"}:
                    continue
                tag = parent.name if parent is not None else "text"
                if buf_parts and parent is not buf_parent:
                    flush()
                buf_tag, buf_parent = tag, parent
                buf_parts.append(str(node))
            elif getattr(node, "name", None) == "br":
                flush()
        flush()
        return blocks

    # -- chapter ------------------------------------------------------- #

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.raw_soup(chapter.url)
        body = soup.select_one(self.body_selector)
        if body is None:
            raise LNException(f"No chapter body at {chapter.url}")
        for tag in body.find_all(["script", "style", "iframe", "form", "ins"]):
            tag.decompose()
        text = body.get_text(" ", strip=True)
        words = len(text.split())
        if words < 400 and (
            (self.locked_re and self.locked_re.search(text)) or _PROMO_RE.search(text)
        ):
            raise LNException(f"Locked chapter (promo stub): {chapter.url}")
        if words < 150 and len(body.find_all("img")) >= 10:
            raise LNException(f"Image-only chapter: {chapter.url}")
        for el in list(body.find_all(["p", "div", "span"])):
            if getattr(el, "decomposed", False) or el.find(["p", "div"]):
                continue
            leaf = _clean(el.get_text(" ", strip=True))
            if not leaf:
                continue
            if len(leaf) <= 400 and (
                _NAV_RE.fullmatch(leaf) or _WATERMARK_RE.search(leaf) or _PROMO_RE.search(leaf)
            ):
                el.decompose()
                continue
            # trailing nav after a <br> inside a kept leaf (a translator
            # note sharing its paragraph with "novel info // next chapter")
            tail_strings: list[NavigableString] = []
            after_br = False
            for node in el.descendants:
                if getattr(node, "name", None) == "br":
                    after_br = True
                    tail_strings = []
                elif after_br and isinstance(node, NavigableString):
                    tail_strings.append(node)
            if tail_strings:
                suffix = _clean("".join(str(s) for s in tail_strings))
                if suffix and _NAV_RE.fullmatch(suffix):
                    for node in tail_strings:
                        node.extract()
        chapter.body = self.cleaner.extract_contents(body)
        return
