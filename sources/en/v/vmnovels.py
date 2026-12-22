"""vmnovels.com (Vanilla Muse): WordPress, one post category = one novel.

Catalog: the WordPress REST categories, minus the site's non-novel buckets
(fanfiction, recap, recommendation, uncategorized). Chapters: the posts of the
category, oldest first, with bodies from ``content.rendered``. Each novel also has
an info post (Title / Author / Genre / Status lines); it gives the metadata and is
not a chapter. Protected posts are locked and skipped. Patreon tier pages (price
lists, '<Title> – Patreon') are not chapters; supporter shout-outs and site promo
lines ('As chosen by Patreon Vote...', 'Bonus Ko-Fi Update!...') are dropped.
"""

from html import unescape
import logging
import re
from typing import Any, Dict, List

from lncrawl.core import Chapter, Novel, NovelStatus, PageSoup, Volume
from lncrawl.exceptions import LNException
from lncrawl.templates.wpcategory import WpCategoryTemplate

logger = logging.getLogger(__name__)
_MAX_PAGES = 50
_NON_NOVEL_RE = re.compile(r"(fanfictions?|recaps?|recommendations?|uncategorized)")
# Info post: 'Author : ... Genre : ...' near its top; a chapter never has both.
_INFO_RE = re.compile(r"Author\s*:")
_GENRE_RE = re.compile(r"Genres?\s*:")
_TRANSLATION_STATUS_RE = re.compile(r"Translation Status\s*:\s*(\w+)", re.IGNORECASE)
_ORIGIN_STATUS_RE = re.compile(r"Status in Country of Origin\s*:[^()]*\((\w+)\)", re.IGNORECASE)
_AUTHOR_RE = re.compile(
    r"Author\s*:\s*(.+?)\s*(?=Genres?\s*:|Status|Translation|Raws?\s*:|Novel Updates|Patreon|Table of Contents|$)",
    re.IGNORECASE,
)
_GENRE_VALUE_RE = re.compile(
    r"Genres?\s*:\s*(.+?)\s*(?=Status|Translation|Raws?\s*:|Novel Updates|Patreon|Table of Contents|$)",
    re.IGNORECASE,
)
_SUMMARY_RE = re.compile(r"Summary\s*(?:\[[^\]]*\])?\s*", re.IGNORECASE)
# Table-of-contents posts ('<Novel> – Contents') are not chapters.
_TOC_RE = re.compile(
    r"(\bcontents|\bT\.?O\.?C\.?|characters?(\s+list)?|locations?|glossary|\d+\s*[–-]\s*\d+)\s*$",
    re.IGNORECASE,
)
# Prev | Contents | Next navigation paragraph.
_NAV_RE = re.compile(r"^(prev|previous)\b.*\b(contents?|next)\b", re.IGNORECASE)
# Site credit / watermark / promo lines ('Support the translator...', 'As chosen by Patreon
# Vote...', 'Bonus Ko-Fi Update!...', supporter thank-yous); long blocks are left alone.
_CREDIT_RE = re.compile(
    r"(vmnovels|support the translator|read this on|reading this anywhere else"
    r"|patreon|ko-?fi|brought to you by)",
    re.IGNORECASE,
)
# A watermark pasted inside a story paragraph; narrower, so a linked note stays.
_WATERMARK_RE = re.compile(
    r"(vmnovels|support the translator|read this on|reading this anywhere else|brought to you by)",
    re.IGNORECASE,
)
_CREDIT_MAX = 400
# Translator note ('T/N: ...', '[T/N: ...]'): a note, not a site credit.
_TN_RE = re.compile(r"^\s*\[?\s*t/n\b", re.IGNORECASE)
# Trailing credits of the info post's Summary section.
_CREDITS_RE = re.compile(
    r"\s*Translations?\s+(?:in|into|by|are\s+by)\b.*$",
    re.IGNORECASE | re.DOTALL,
)


# Patreon tier page: title ends in '– Patreon', or a short price list ('Level A ($80)').
_PATREON_TITLE_RE = re.compile(r"[–—-]\s*patreon\s*$", re.IGNORECASE)
_TIER_RE = re.compile(r"\(\$\d+\)")
_PATREON_PAGE_RE = re.compile(r"Public Chapters|Back to Information|patreon", re.IGNORECASE)
# Supporter shout-out: a paragraph naming patrons, coffees, etc.; name-only lines follow it.
_SHOUTOUT_RE = re.compile(
    r"\b(patrons?|patreon|supporters?|coffees?|cookies|shout[- ]?outs?|donat\w*|treats?)\b",
    re.IGNORECASE,
)
_HEADING_RE = re.compile(
    r"^(chapter|ch\.|part|volume|vol\.|book|arc|episode|prologue|epilogue|interlude|extra|bonus"
    r"|next|prev|previous|link|pw|password|t/n)\b|^\[|^\d+(\.\d+)?\s*[–-]",
    re.IGNORECASE,
)
# 'PW: x', 'Next Chapter: x', 'Q : x': labels, not names.
_LABEL_RE = re.compile(r"^[A-Za-z][\w’' /]{0,24}:")


def _is_name_line(text: str) -> bool:
    if not text or len(text) > 60 or re.search(r"[.!?…。！？:]$", text):
        return False
    if _HEADING_RE.match(text) or _LABEL_RE.match(text):
        return False
    # A name with a letter, or a bare decoration such as '(*⌒▽⌒*)θ～♪'.
    return bool(re.search(r"[^\W\d_]", text)) or len(text) <= 40


def _segments(p: PageSoup) -> List[str]:
    """Text of each line of a paragraph; a <br> starts a new line."""
    parts = re.split(r"<br\s*/?>", p.inner_html, flags=re.IGNORECASE)
    texts = [" ".join(PageSoup.create(x).get_text(" ", strip=True).split()) for x in parts]
    return [t for t in texts if t]


def _is_name_block(p: PageSoup) -> bool:
    """A paragraph whose every <br>-separated line is a name (a patron list)."""
    lines = _segments(p)
    return bool(lines) and all(_is_name_line(t) for t in lines)


def _drop_supporter_blocks(paras: List[PageSoup]) -> None:
    """Drop a shout-out paragraph with the name-only paragraphs after it.

    A block counts when names follow the shout-out or when it is the post's last
    paragraph. A chapter heading or a paragraph of story ends the run.
    """
    texts = [" ".join(p.get_text(" ", strip=True).split()) for p in paras]
    drop = set()
    for i, t in enumerate(texts):
        if len(t) > 200 or "T/N" in t or _HEADING_RE.match(t) or not _SHOUTOUT_RE.search(t):
            continue
        j = i + 1
        while j < len(texts) and _is_name_block(paras[j]):
            j += 1
        if j > i + 1 or j == len(texts):
            drop.update(range(i, j))
    for i in sorted(drop):
        paras[i].decompose()


def _is_promo(text: str) -> bool:
    """A site credit/promo line; a translator note ('T/N: ...') is content."""
    return len(text) < _CREDIT_MAX and not _TN_RE.match(text) and bool(_CREDIT_RE.search(text))


def _strip_promo(soup: PageSoup) -> bool:
    """Drop credit/promo paragraphs and credit-wrapped spans; True if anything went."""
    notes = set()
    for para in soup.find_all("p"):
        if _TN_RE.match(para.get_text(" ", strip=True)):
            notes.add(id(para.tag))
    changed = False
    for span in soup.find_all("span"):
        parent = span.closest("p")
        if parent and id(parent.tag) in notes:
            continue
        if _WATERMARK_RE.search(span.get_text(" ", strip=True)):
            span.decompose()
            changed = True
    for para in soup.find_all("p"):
        if id(para.tag) in notes:
            continue
        if _is_promo(" ".join(para.get_text(" ", strip=True).split())):
            para.decompose()
            changed = True
    return changed


def _text(html: str) -> str:
    return unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html or ""))).strip()


class VMNovelsCrawler(WpCategoryTemplate):
    base_url = [
        "https://www.vmnovels.com/",
        "https://vmnovels.com/",
    ]
    language = "en"
    # Non-novel buckets are matched by _NON_NOVEL_RE, not by the template's set.
    excluded_categories = set()

    category_search = True
    skip_locked_posts = True
    body_from_rest = True

    def _categories(self, query: str, pages: int) -> List[Dict[str, Any]]:
        cats = super()._categories(query, pages)
        return [c for c in cats if not _NON_NOVEL_RE.fullmatch(c.get("slug", "").lower())]

    def _posts(self, cat: Dict[str, Any]) -> List[Dict[str, Any]]:
        posts: List[Dict[str, Any]] = []
        for page in range(1, _MAX_PAGES + 1):
            data = self._api(
                f"posts?categories={cat['id']}&per_page=100&page={page}"
                "&orderby=date&order=asc&_fields=id,link,title,content.rendered,content.protected"
            )
            if not isinstance(data, list) or not data:
                break
            posts += data
            if len(data) < 100 or len(posts) >= cat.get("count", float("inf")):
                break
        return posts

    def _parse_info(self, text: str, novel: Novel) -> None:
        m = _AUTHOR_RE.search(text)
        if m and m.group(1).strip():
            novel.author = re.sub(r"\s+", " ", m.group(1)).strip()
        m = _GENRE_VALUE_RE.search(text)
        if m:
            novel.tags = [g.strip() for g in m.group(1).split(",") if g.strip()]
        m = _TRANSLATION_STATUS_RE.search(text) or _ORIGIN_STATUS_RE.search(text)
        if m:
            novel.status = NovelStatus.__members__.get(
                (m.group(1) or "").lower(), NovelStatus.unknown
            ).value
        m = _SUMMARY_RE.search(text)
        if m:
            synopsis = _SUMMARY_RE.sub("", text[m.end() :]).strip()
            novel.synopsis = _CREDITS_RE.sub("", synopsis).strip()

    def read_novel(self, novel: Novel) -> None:
        cat = self.novel_category(novel)
        self._category = cat
        novel.title = unescape(str(cat["name"] or "")).strip()
        info_found = False
        locked = 0
        seen = set()
        for p in self._posts(cat):
            html = (p.get("content") or {}).get("rendered") or ""
            text = _text(html)
            # The info post is the first match; it is metadata, not a chapter.
            if _INFO_RE.search(text[:1500]) and _GENRE_RE.search(text[:1500]):
                if not info_found:
                    self._parse_info(text, novel)
                    info_found = True
                continue
            title = unescape(p.get("title", {}).get("rendered", "")).strip()
            if _TOC_RE.search(title):
                continue
            if _PATREON_TITLE_RE.search(title) or (
                len(text) < 400 and _TIER_RE.search(text) and _PATREON_PAGE_RE.search(text)
            ):
                continue
            if (p.get("content") or {}).get("protected") or (
                self.locked_title_re and self.locked_title_re.search(title)
            ):
                locked += 1
                continue
            if p["link"] in seen:
                continue
            seen.add(p["link"])
            novel.chapters.append(
                Chapter(
                    id=len(novel.chapters) + 1,
                    title=title,
                    url=p["link"],
                    volume=1,
                    post_id=p["id"],
                )
            )
        if locked:
            logger.info("Skipped %d locked chapter(s) of %s", locked, novel.url)
        if not novel.chapters:
            raise LNException(f"No unlocked chapters for {novel.url}")
        novel.volumes = [Volume(id=1)]

    def parse_chapter_body(self, soup: PageSoup, chapter: Chapter) -> None:
        if not soup:
            return
        # Supporter shout-outs first: they name the paragraphs that follow them.
        _drop_supporter_blocks(soup.find_all("p"))
        _strip_promo(soup)
        for para in soup.find_all("p"):
            links = para.find_all("a")
            text = para.get_text(" ", strip=True)
            # Nav line, or a list of Patreon early-access links added to the post.
            if (_NAV_RE.match(text) and len(text) < 300) or (
                links and all("patreon.com" in (a.get("href") or "") for a in links)
            ):
                para.decompose()
        super().parse_chapter_body(soup, chapter)
