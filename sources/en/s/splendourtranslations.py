"""splendourtranslations.blogspot.com (Splendour Translations): English fan
translations of Chinese web novels, Blogger, one label per novel.

The catalog is the Blogger label list minus the site's own name label
(which co-labels chapters of other novels). The home menu is stale — most
of its ``/p/`` links are dead (404, no static page in the feed, no posts)
— so it is never used; novels are discovered from the labels alone, and
a label with no posts cannot appear.

Novel pages (``/p/<slug>`` in the static-pages feed) carry the cover and
the synopsis: the prose between the "Synopsis:" heading and the "Table
of Contents" heading. A label is matched to its page by title
containment ("After The Empresses..." the label is the page title without
the comma), and an opaque code label -- whose posts carry no novel-title
prefix and no link to the page -- by the page's table of contents: the
page whose chapter links intersect the label's posts. The code label's
real title then comes from that page, with no code change when a new
code label appears. One listed novel has no page on this host; its cover
is the image heading every chapter post (the same file on every post).

Chapter posts are complete and free on the site (all 96 posts sampled
through the feed are 850+ words; the newest chapter of every novel was
read in full). The "+N Advance chapters" Patreon notices are header and
footer advertising only and are stripped from the body, together with
the << Table of Contents >> / << Back >> / << Next >> navigation, the
site-name line and the "Translator:" footer credit line. Chapters hosted
on other blogs (a sister translation blog carries earlier chapters of
two novels) are not read. Embedded "(T/N: ...)" translator notes inside
the story are content and kept.

Translators are read from the chapter footers ("Translator: X") of the
label's newest posts when the site names one. The site states no
original author, status, genres or tags anywhere, so those stay empty
(status unknown).
"""

from __future__ import annotations

import logging
import re
from typing import Any, cast
import unicodedata

from bs4 import Tag

from lncrawl.core.models import Chapter, Novel, NovelStatus
from lncrawl.exceptions import LNException
from lncrawl.templates.blogger import BloggerLabelTemplate, _alt_link

logger = logging.getLogger(__name__)

#: end-of-post chrome line (navigation, Patreon pledge/advance notices,
#: site name, bare Patreon URL, footnote thanks, translator credit),
#: matched in full against a short leaf element's text
_CHROME_RE = re.compile(
    r"(?:<<[^>]*>>\s*)+"
    r"|(?:previous|next)\s+chapter(?:\s*(?:previous|next)\s+chapter)*"
    r"|splendour\s+translations\s*\.?"
    r"|.{2,}patreon.*"
    r"|.*become a patron.*"
    r"|become a member!?"
    r"|-to be continued!?"
    r"|t/n:\s*thanks for reading!?"
    r"|(?:\*+\s*)?translator:\s*\S+(?:\s+\S+){0,3}"
    r"|(?:\*+\s*)?translated by\s+.{1,40}"
    r"|https?://(?:www\.)?patreon\.com/\S*"
    r"|#readat\S+.*",
    re.IGNORECASE,
)
#: a "***" separator is chrome only when a chrome line follows it
_STAR_RE = re.compile(r"^\*+$")
#: a punctuation-only fragment left behind when a chrome line is split
#: across inline elements ("Splendour Translations" + "."); it is dropped
#: only next to a chrome line, so a standalone "..." scene break in the
#: story survives
_PUNCT_FRAG_RE = re.compile(r"^[^\w\s]{1,3}$")
#: "Translator: X" footer credit in a chapter's flattened text
_TRANSLATOR_RE = re.compile(
    r"Translator:\s*(.+?)(?:\*\*\*|Previous Chapter|Next Chapter|<<|$)",
    re.IGNORECASE,
)
#: site chrome served where a cover would sit
_PLACEHOLDER_IMG_RE = re.compile(
    r"blogchoice|logo|header|banner|default|avatar|placeholder", re.IGNORECASE
)
_IMAGE_HREF_RE = re.compile(r"\.(?:jpe?g|png|webp)(?:\?.*)?$", re.IGNORECASE)
_TOC_HEADING_RE = re.compile(r"^Table of Contents\b", re.IGNORECASE)
_TERMINAL_PUNCT = (".", "!", "?", "…", '"', "”", "’", ")")


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def _norm(text: str) -> str:
    """Lowercase alphanumeric-only form ("What's" -> "whats")."""
    folded = unicodedata.normalize("NFKD", (text or "").lower())
    folded = "".join(c for c in folded if unicodedata.category(c) != "Mn")
    return re.sub(r"[^a-z0-9]", "", folded)


def _title_number(title: str) -> tuple[int, ...] | None:
    """The first number in a chapter title as an int tuple, so decimal
    chapters order between integers."""
    m = re.search(r"\d[\d.]*\d|\d", title or "")
    if not m:
        return None
    return tuple(int(p) for p in m.group().split(".") if p)


def _synopsis_from_lines(lines: list[str]) -> str:
    """Synopsis prose between the "Synopsis:" heading and the "Table of
    Contents" heading of a novel page. Fragment lines (a sentence split
    across source lines) are rejoined; complete sentences stand as their
    own paragraph (the site separates them with blank lines)."""
    paras: list[str] = []
    cur = ""
    started = False
    for line in lines:
        if not started:
            m = re.search(r"Synopsis:\s*(.*)$", line)
            if not m:
                continue
            started = True
            line = m.group(1).strip()
            if not line:
                continue
        if _TOC_HEADING_RE.match(line):
            break
        if cur and not cur.rstrip().endswith(_TERMINAL_PUNCT):
            cur = f"{cur} {line}"
        else:
            if cur:
                paras.append(cur)
            cur = line
    if cur:
        paras.append(cur)
    return "\n\n".join(paras)


def _is_placeholder_img(url: str) -> bool:
    return bool(_PLACEHOLDER_IMG_RE.search(url.rsplit("/", 1)[-1]))


def _strip_novel_name(title: str, label: str, novel_title: str) -> str:
    """Drop the novel's own name from a post title ("Chapter 49: <Title>"
    -> "Chapter 49", "<Title> - Chapter 30" -> "Chapter 30"). The comma
    form of the page title and the comma-less label are both tried; a
    title that is nothing but the novel name is kept as is."""
    names = [re.escape(n) for n in {label, novel_title} if n]
    if not names:
        return title
    alt = "|".join(names)
    out = re.sub(rf"^(?:{alt})\s*[-–—:]?\s*", "", title, flags=re.IGNORECASE)
    out = re.sub(rf"\s*[-–—:]?\s*(?:{alt})\s*[-–—:]?\s*$", "", out, flags=re.IGNORECASE)
    out = _clean(out).strip(" -–—:|")
    return out or title


class SplendourTranslationsCrawler(BloggerLabelTemplate):
    extended_features = True
    can_search = True
    base_url = ["https://splendourtranslations.blogspot.com/"]
    language = "en"
    #: the site's own name label co-labels other novels' chapters; it is
    #: never a novel of its own
    excluded_labels = BloggerLabelTemplate.excluded_labels | {"splendour translations"}
    locked_re = re.compile(
        r"Get instant access to all chapters|This chapter is locked"
        r"|unlock (?:this|the) chapter|buy access to this (?:chapter|content)"
        r"|insufficient coins?",
        re.IGNORECASE,
    )

    # -- static pages (titles for the template, content for us) -------- #

    def pages(self) -> dict[str, str]:
        """Static pages feed: slug -> title, as the template, keeping each
        page's content alongside for cover/synopsis/ToC matching."""
        cache = self._cache()
        if cache["pages"] is None:
            data = self.scraper.get_json(
                f"{self.home_url}feeds/pages/default?alt=json&max-results=500"
            )
            titles: dict[str, str] = {}
            contents: dict[str, str] = {}
            for e in data.get("feed", {}).get("entry") or []:
                link = _alt_link(e) or ""
                if "/p/" in link:
                    slug = link.rsplit("/p/", 1)[-1]
                    titles[slug] = e.get("title", {}).get("$t", "").strip()
                    contents[slug] = e.get("content", {}).get("$t", "") or ""
            if self.chapter_page_re:
                titles = {
                    s: t for s, t in titles.items() if not self.chapter_page_re.search(t or "")
                }
                contents = {s: c for s, c in contents.items() if s in titles}
            cache["pages"] = titles
            cache["page_content"] = contents
        return cast(dict[str, str], cache["pages"])

    def _page_content(self, slug: str | None) -> str:
        if not slug:
            return ""
        self.pages()
        contents = cast(dict[str, str], self._cache().get("page_content") or {})
        return contents.get(slug, "")

    def novel_page_slug(
        self, label: str, entries: list[dict[str, Any]] | None = None
    ) -> str | None:
        """The novel page for a label: by title (the page title holding the
        label's words, shortest first), else by table of contents (the
        page whose chapter links intersect the label's posts in at least
        two links when the label has that many -- the only evidence an
        opaque code label leaves), else the template's posts-link-to-page
        rule. Cached per label, misses included."""
        slugs = self._cache()["slugs"]
        if label in slugs:
            return cast("str | None", slugs[label])
        result = self._slug_by_title(label) or self._slug_by_toc(label, entries)
        if result is None:
            return super().novel_page_slug(label, entries)
        slugs[label] = result
        return result

    def _slug_by_title(self, label: str) -> str | None:
        want = _norm(label)
        best: tuple[int, str] | None = None
        for slug, title in self.pages().items():
            norm = _norm(title)
            if len(want) >= 4 and norm and want in norm:
                cand = (len(norm), slug)
                if best is None or cand < best:
                    best = cand
        return best[1] if best else None

    def _slug_by_toc(self, label: str, entries: list[dict[str, Any]] | None) -> str | None:
        if entries is None:
            entries = self.label_posts(label)
        posts = {link.rstrip("/") for e in entries if (link := _alt_link(e))}
        if not posts:
            return None
        self.pages()
        contents = cast(dict[str, str], self._cache().get("page_content") or {})
        want_hits = min(2, len(posts))
        best: tuple[int, str] | None = None
        for slug, content in contents.items():
            if self.excluded_page_re.search(slug[:-5]):
                continue
            hrefs = {
                str(a["href"]).rstrip("/") for a in self.raw_make_soup(content).select("a[href]")
            }
            hits = len(posts & hrefs)
            if hits >= want_hits and (
                best is None or hits > best[0] or (hits == best[0] and slug < best[1])
            ):
                best = (hits, slug)
        return best[1] if best else None

    # -- novel --------------------------------------------------------- #

    def parse_toc(self, soup: Any, novel: Novel) -> None:
        super().parse_toc(soup, novel)
        # A bulk-uploaded batch can publish out of chapter order: when
        # every chapter title carries its number, reading order is
        # number order.
        keyed: list[tuple[tuple[int, ...], int]] = []
        for i, c in enumerate(novel.chapters):
            num = _title_number(c.title)
            if num is None:
                break
            keyed.append((num, i))
        else:
            chapters = [novel.chapters[i] for _, i in sorted(keyed)]
            novel.chapters = chapters
            for i, c in enumerate(chapters, 1):
                c.id = i

    def _first_cover(self, soup: Tag) -> str | None:
        """The heading image's URL: the wrapping link's full-size file
        when it points at an image, else the image's own URL."""
        for img in soup.find_all("img"):
            anchor = img.find_parent("a", href=True)
            href = str(anchor["href"]) if anchor else ""
            candidate = href if _IMAGE_HREF_RE.search(href) else self.image_url(img)
            if candidate and not _is_placeholder_img(candidate):
                return candidate
        return None

    def parse_novel_extras(self, novel: Novel, label: str) -> None:
        for c in novel.chapters:
            c.title = _strip_novel_name(c.title or "", label, novel.title)

        slug = self.novel_page_slug(label)
        content = self._page_content(slug)
        if content:
            soup = self.raw_make_soup(content)
            cover = self._first_cover(soup)
            if cover:
                novel.cover_url = cover
            lines = [x.strip() for x in soup.get_text("\n").split("\n") if x.strip()]
            synopsis = _synopsis_from_lines(lines)
            if synopsis:
                novel.synopsis = synopsis
        else:
            # No novel page on this host: every chapter post heads itself
            # with the same cover image.
            for e in self.label_posts(label):
                cover = self._first_cover(self.raw_make_soup(e.get("content", {}).get("$t", "")))
                if cover:
                    novel.cover_url = cover
                    break

        translators: list[str] = []
        for e in self.label_posts(label):
            text = _clean(
                self.raw_make_soup(e.get("content", {}).get("$t", "")).get_text(" ", strip=True)
            )
            m = _TRANSLATOR_RE.search(text)
            if m:
                name = _clean(m.group(1)).strip(" *-")
                if name and name not in translators:
                    translators.append(name)
        if translators:
            novel.translators = translators

        novel.status = NovelStatus.unknown.value

    # -- chapter ------------------------------------------------------- #

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.raw_soup(chapter.url)
        body = soup.select_one(self.body_selector)
        if body is None:
            raise LNException(f"No chapter body at {chapter.url}")
        text = body.get_text(" ", strip=True)
        if self.locked_re and self.locked_re.search(text):
            raise LNException(f"Locked chapter: {chapter.url}")
        for tag in body.find_all(["script", "style", "iframe", "form", "ins"]):
            tag.decompose()
        # Header/footer chrome is fragmented across inline elements
        # around the story (which lives in long ones): drop the outermost
        # short element whose whole text is nothing but site navigation,
        # a Patreon notice or a footer credit. A "***" separator goes
        # only when a chrome line follows it in the snapshot.
        elements = body.find_all(["p", "div", "span", "li", "b", "i", "u"])
        texts = [_clean(el.get_text(" ", strip=True)) for el in elements]

        def near_chrome(idx: int) -> bool:
            # a chrome line within the two nearest non-empty neighbours
            for step in (-1, 1):
                seen = 0
                j = idx + step
                while 0 <= j < len(texts):
                    if texts[j]:
                        seen += 1
                        if len(texts[j]) <= 250 and _CHROME_RE.fullmatch(texts[j]):
                            return True
                        if seen >= 2:
                            break
                    j += step
            return False

        for idx, (el, el_text) in enumerate(zip(elements, texts)):
            if getattr(el, "decomposed", False):
                continue
            if 0 < len(el_text) <= 250 and (
                _CHROME_RE.fullmatch(el_text)
                or (
                    _PUNCT_FRAG_RE.match(el_text)
                    and not _STAR_RE.fullmatch(el_text)
                    and near_chrome(idx)
                )
            ):
                el.decompose()
        for idx, (el, el_text) in enumerate(zip(elements, texts)):
            if getattr(el, "decomposed", False):
                continue
            if _STAR_RE.fullmatch(el_text):
                following = [t for t in texts[idx + 1 : idx + 8] if t][:4]
                if any(len(t) <= 250 and _CHROME_RE.fullmatch(t) for t in following):
                    el.decompose()
        out = self.cleaner.extract_contents(body)
        # a bare text fragment (".") left where a chrome line was split
        # across inline elements can head a paragraph or stand alone in
        # one; drop both shapes (a "..." scene break is neither)
        out = re.sub(r"<p>(?:<[^>]+>)*\s*[.:]\s*(?:</[^>]+>\s*)*</p>", "", out)
        chapter.body = re.sub(r"(<p>(?:<[^>]+>)*)\s*[.:]\s+", r"\1", out)
        return
