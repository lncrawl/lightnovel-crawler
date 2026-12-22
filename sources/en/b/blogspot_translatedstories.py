"""blogspot-translatedstories.blogspot.com (A Dreamer's World) — English
translations of Chinese web novels, Blogger, one label per novel.

Titles come from the site's novel index page when it lists the novel, else the
novel page, else the post titles, else the label code. Chapter bodies are free
text: the "Read at:" line, separator lines and nav are removed. Nav is a link whose
text is Previous/Next, or Previous/Next text beside an arrow or with both words; a
bare "Next." is prose. Author, synopsis and cover come from the label's novel page: the static page whose
text links to the label's posts (novel pages link their chapters), else the page titled
with the label code. A label with no such page keeps these fields empty. A novel
whose posts carry the NSFW or SMUT label is marked adult.
"""

from __future__ import annotations

import logging
import re
from typing import Any, cast
from urllib.parse import quote, urlparse

from bs4 import Tag
from slugify import slugify

from lncrawl.core.models import Chapter, Novel, NovelStatus
from lncrawl.exceptions import LNException
from lncrawl.templates.blogger import BloggerLabelTemplate

logger = logging.getLogger(__name__)

#: a previous/next word, with "chapter" after it when there is one
_NAV_WORD_RE = re.compile(r"\b(?:previous|next)(?:\s+chapter)?\b", re.IGNORECASE)
#: an arrow or angle quote: the mark that makes a bare previous/next word nav
_ARROW_RE = re.compile(r"[«»‹›←→⇐⇒<>]")
#: "<<Previous- Next>>" inside a longer text
_INLINE_RE = re.compile(r"<<\s*previous\W{0,4}next\s*>>", re.IGNORECASE)
#: a whole text that is only a separator run ("-----", "_____", "<<<")
_SEP_RE = re.compile(r"[\s\-–—_~|*=]*[-–—_]{3,}[\s\-–—_~|*=]*|[\s<>«»]*[<>«»]{2,}[\s<>«»]*")
_ADULT_LABELS = {"nsfw", "smut"}
#: a translator's note label at the start of a paragraph (kept, even when it mentions a patreon)
_TN_RE = re.compile(r"^\W*(?:t\s*/\s*n|tl\s*note|translator'?s?\s+note)\b", re.IGNORECASE)
#: a shoutout, patron or donation mention; a short paragraph with one is promo
_PROMO_TERM = (
    r"\bshout\s*-?\s*outs?\b|\bpatreon\b|\bko-?fi\b|\bkofi\b|\bpaypal\b|\bbuy me a coffee\b"
    r"|\bmember of my\b|\bpatron members?\b|\bthank\w*\b[^.!?\n]{0,80}@"
)
_PROMO_RE = re.compile(_PROMO_TERM, re.IGNORECASE)
#: the sentence holding a promo term, inside a translator's note
_PROMO_SENT_RE = re.compile(r"[^.!?\n]*(?:" + _PROMO_TERM + r")[^.!?\n]*[.!?]*\s*", re.IGNORECASE)
#: a promo paragraph is short; a longer one is story text
_PROMO_MAX = 300
#: a status word in a page title or a novel page's first line, to a status
_STATUS_WORDS = [
    (re.compile(r"complet", re.IGNORECASE), NovelStatus.completed.value),
    (re.compile(r"hiatus", re.IGNORECASE), NovelStatus.hiatus.value),
    (re.compile(r"dropped", re.IGNORECASE), NovelStatus.cancelled.value),
    # handed over to another group: this site's translation stopped
    (re.compile(r"continued by", re.IGNORECASE), NovelStatus.cancelled.value),
    (re.compile(r"^updat", re.IGNORECASE), NovelStatus.ongoing.value),
]
_BRACKET_RE = re.compile(r"\(([^()]*)\)")
_NO_VALUE = {"unknown", "n/a", "na", "none", "-"}
#: "Author: X" on a novel page; the value ends at the next field label
_AUTHOR_RE = re.compile(
    r"\bAuthors?:\s*(.+?)\s*(?=\b(?:Translators?|Chapters?|Sypnosis|Synopsis|Status|Genres?|Tags?)\b|$)",
    re.IGNORECASE,
)
#: the synopsis heading on a novel page (the site spells it "Sypnosis")
_SYNOPSIS_HEAD_RE = re.compile(r"^(?:sypnosis|synopsis|summary)\s*:?$", re.IGNORECASE)
#: what ends the synopsis: the table of contents, a chapter line, or another field
_SYNOPSIS_END_RE = re.compile(
    r"^(?:\|?\s*table of contents\s*\||chapters?\b|translators?\b|authors?\b|status\b|genres?\b|tags?\b)",
    re.IGNORECASE,
)


def _is_nav_text(text: str, linked: bool) -> bool:
    """True for nav text with its context. A link whose whole text is a previous/next
    word is nav. Plain text is nav only with an arrow beside the word, or with both
    Previous and Next; a bare "Next." or "Previous was better" is prose."""
    t = " ".join(text.split())
    if re.fullmatch(r"[\W_]*(?:previous|next)\s+chapter[\W_]*", t, re.IGNORECASE):
        return True
    words = _NAV_WORD_RE.findall(t)
    if not words or re.sub(r"[\W_]+", "", _NAV_WORD_RE.sub("", t)):
        return False
    return linked or len(words) >= 2 or bool(_ARROW_RE.search(t))


def _status_of(word: str) -> str | None:
    """The project status of a bracketed word: "On Hiatus" -> hiatus, "Dropped" -> cancelled."""
    word = (word or "").strip()
    for pattern, status in _STATUS_WORDS:
        if pattern.search(word):
            return status
    return None


def _body_status(body: Tag) -> str | None:
    """A bracketed status word on the novel page's first lines, e.g. "Title (On Hiatus)"."""
    lines = [x.strip() for x in body.get_text("\n", strip=True).split("\n") if x.strip()]
    for line in lines[:3]:
        for word in _BRACKET_RE.findall(line):
            status = _status_of(word)
            if status:
                return status
    return None


def _strip_promo(body: Tag) -> None:
    """Remove shoutout paragraphs and patron lists. A translator's note stays: only its
    promo sentence goes, and the note is dropped only when nothing else is left."""
    for el in body.find_all(["p", "div", "li"]):
        if getattr(el, "decomposed", False):
            continue
        text = " ".join(el.get_text(" ", strip=True).split())
        if not text:
            continue
        if _TN_RE.match(text):
            removed = False
            for s in el.find_all(string=True):
                new = _PROMO_SENT_RE.sub("", str(s))
                if new != str(s):
                    removed = True
                    s.replace_with(new)
            if removed:
                rest = _TN_RE.sub("", " ".join(el.get_text(" ", strip=True).split()))
                if not re.search(r"[^\W_]", rest):
                    el.decompose()
        elif len(text) <= _PROMO_MAX and _PROMO_RE.search(text):
            el.decompose()


def _page_code(title: str) -> str:
    """Comparable code of a page or label title: "IER: NP (Dropped)" -> "iernp"."""
    return re.sub(r"[^a-z0-9]", "", re.sub(r"\s*\([^()]*\)\s*$", "", title or "").lower())


def _page_synopsis(body: Tag) -> str:
    """The lines under the synopsis heading, up to the table of contents or the next field."""
    lines = [x.strip() for x in body.get_text("\n", strip=True).split("\n")]
    start = next((i + 1 for i, x in enumerate(lines) if _SYNOPSIS_HEAD_RE.match(x)), None)
    if start is None:
        return ""
    out: list[Any] = []
    for x in lines[start:]:
        if not x:
            continue
        if _SYNOPSIS_END_RE.match(x):
            break
        out.append(x)
    return "\n".join(out)


class BlogspotTranslatedStoriesCrawler(BloggerLabelTemplate):
    extended_features = True
    can_search = True
    base_url = ["https://blogspot-translatedstories.blogspot.com/"]
    language = "en"
    #: content tags and mixed tags, not novels
    excluded_label_re = re.compile(r"^(?:translation|info|nsfw|smut|original)$", re.IGNORECASE)
    #: a bracketed status after a page title, then the default cuts
    page_title_cut_re = re.compile(
        r"\s*\([^()]*(?:complet|hiatus|updat|dropped|going|continued)[^()]*\)\s*$"
        r"|\s*[-–—|:~]+\s*(?:table of contents|toc|index|chapter list|chapters)\s*$"
        r"|\s+~\s+.*$",
        re.IGNORECASE,
    )
    #: "2|Title" numbered posts are chapters, not a novel-title prefix
    post_title_chapter_re = re.compile(
        r"^\s*\d+\s*\|.*$"
        r"|\s*(?:[-–—:|~]\s*)?\b(?:chapter|chap\.?|ch\.?|episode|ep\.?|part|prologue"
        r"|epilogue|extra|side story|bonus|book|bab|vol(?:ume)?\.?)\b.*$",
        re.IGNORECASE,
    )

    def pages(self) -> dict[str, str]:
        """Static pages feed (slug.html -> title), titled by the index page where it lists
        them. A page titled "CODE" or "CODE (status)" is also keyed by its label code."""
        index = self._index_titles()
        pages: dict[str, str] = {}
        for s, t in super().pages().items():
            pages[s] = index.get(s) or t
            m = re.match(r"^\s*([^()]+?)\s*(?:\(|$)", t)
            if m and slugify(m.group(1)):
                pages.setdefault(f"{slugify(m.group(1))}.html", pages[s])
        return pages

    def _index_titles(self) -> dict[str, str]:
        """The novel index page's links to novel pages: slug.html -> title."""
        cache = self._cache()
        if "index" not in cache:
            soup = self.raw_soup(f"{self.home_url}p/novel-lists.html")
            titles: dict[str, str] = {}
            for a in soup.select("a[href*='/p/']"):
                slug = str(a["href"]).rsplit("/p/", 1)[-1].split("?")[0].split("#")[0]
                title = a.get_text(" ", strip=True)
                if slug.endswith(".html") and title:
                    titles.setdefault(slug, title)
            cache["index"] = titles
        return cast(dict[str, str], cache["index"])

    def _label_terms(self, label: str) -> set[str]:
        """Lowercase categories of the label's posts (summary feed, paged)."""
        terms = self._cache().setdefault("terms", {})
        if label not in terms:
            found: set[str] = set()
            start = 1
            for _ in range(20):
                data = self.scraper.get_json(
                    f"{self.home_url}feeds/posts/summary/-/{quote(label, safe='')}"
                    f"?alt=json&max-results=150&start-index={start}"
                )
                feed = data.get("feed", {}) or {}
                batch = feed.get("entry") or []
                found.update(
                    c.get("term", "").lower() for e in batch for c in e.get("category", [])
                )
                start += len(batch)
                total = int(feed.get("openSearch$totalResults", {}).get("$t", 0) or 0)
                if not batch or start > total:
                    break
            terms[label] = found
        return cast(set[str], terms[label])

    def parse_novel_extras(self, novel: Novel, label: str) -> None:
        """Status from the bracketed word of the novel page's title; adult when any
        post of the novel carries the NSFW or SMUT label; author, synopsis and cover
        from the novel page."""
        slug = self.novel_page_slug(label)
        title = super().pages().get(slug, "") if slug else ""
        m = re.search(r"\(([^()]*)\)\s*$", title or "")
        novel.status = (_status_of(m.group(1)) if m else None) or NovelStatus.unknown.value
        novel.is_adult = bool(self._label_terms(label) & _ADULT_LABELS)
        self._fill_from_novel_page(novel, label)

    def novel_page_slug(
        self, label: str, entries: list[dict[str, Any]] | None = None
    ) -> str | None:
        """The page the template matches from the label's posts; else the novel page whose
        text links to the label's posts (novel pages link their chapters, not the reverse)."""
        slug = super().novel_page_slug(label, entries)
        if slug:
            return slug
        found = self._cache().setdefault("page_of", {})
        if label not in found:
            found[label] = self._page_of_label(label)
        return cast("str | None", found[label])

    @staticmethod
    def _post_key(url: str) -> str:
        """The year/month/file part of a post URL (the same for the feed's and a page's link)."""
        return "/".join(urlparse(url).path.rstrip("/").split("/")[-3:])

    def _label_post_keys(self, label: str) -> set[str]:
        """Post keys of the label's posts (summary feed, paged)."""
        cache = self._cache().setdefault("post_keys", {})
        if label not in cache:
            keys: set[str] = set()
            start = 1
            for _ in range(20):
                data = self.scraper.get_json(
                    f"{self.home_url}feeds/posts/summary/-/{quote(label, safe='')}"
                    f"?alt=json&max-results=150&start-index={start}"
                )
                feed = data.get("feed", {}) or {}
                batch = feed.get("entry") or []
                for e in batch:
                    for link in e.get("link", []):
                        if link.get("rel") == "alternate":
                            keys.add(self._post_key(link.get("href", "")))
                start += len(batch)
                total = int(feed.get("openSearch$totalResults", {}).get("$t", 0) or 0)
                if not batch or start > total:
                    break
            cache[label] = keys
        return cast(set[str], cache[label])

    def _page_post_keys(self, slug: str) -> set[str]:
        """Post keys of the post links in a novel page's text."""
        cache = self._cache().setdefault("page_keys", {})
        if slug not in cache:
            body = self.raw_soup(f"{self.home_url}p/{slug}").select_one("div.post-body")
            links = body.select("a[href]") if body else []
            keys = {self._post_key(str(a["href"])) for a in links}
            cache[slug] = {k for k in keys if re.fullmatch(r"\d{4}/\d{2}/.+", k)}
        return cast(set[str], cache[slug])

    def _page_of_label(self, label: str) -> str | None:
        """The static page whose text links to the most of the label's posts; failing that,
        the page whose title carries the label's code ("DUAARM (Complete in Novel Updates)")."""
        posts = self._label_post_keys(label)
        best: tuple[int, str | None] = (0, None)
        if posts:
            for slug in super().pages():
                if self.excluded_page_re.search(slug[:-5]):
                    continue
                n = len(self._page_post_keys(slug) & posts)
                if n > best[0]:
                    best = (n, slug)
        if best[1]:
            return best[1]
        key = _page_code(label)
        for slug, title in super().pages().items():
            if key and _page_code(title) == key:
                return slug
        return None

    def _fill_from_novel_page(self, novel: Novel, label: str) -> None:
        """Author ("Author: X"), synopsis (under "Sypnosis") and cover (the page's first
        image) from the novel page. A label with no such page keeps these fields empty."""
        slug = self.novel_page_slug(label)
        if not slug:
            return
        body = self.raw_soup(f"{self.home_url}p/{slug}").select_one("div.post-body")
        if body is None:
            logger.warning("No novel page text for %s", label)
            return
        if novel.status == NovelStatus.unknown.value:
            novel.status = _body_status(body) or NovelStatus.unknown.value
        m = _AUTHOR_RE.search(body.get_text(" ", strip=True))
        name = m.group(1).strip(" :|") if m else ""
        if name and len(name) <= 120 and name.lower() not in _NO_VALUE:
            novel.author = name
        synopsis = _page_synopsis(body)
        if synopsis:
            novel.synopsis = synopsis
        img = body.select_one("img")
        if img:
            novel.cover_url = self.image_url(img)

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.raw_soup(chapter.url)
        body = soup.select_one(self.body_selector)
        if body is None:
            raise LNException(f"No chapter body at {chapter.url}")
        if self.locked_re and self.locked_re.search(body.get_text(" ", strip=True)):
            raise LNException(f"Locked chapter (early access): {chapter.url}")
        for a in body.find_all("a"):
            if _is_nav_text(a.get_text(" ", strip=True), linked=True):
                a.decompose()
        for s in body.find_all(string=True):
            t = str(s)
            if (
                t.strip().startswith("Read at:")
                or _is_nav_text(t, linked=False)
                or _SEP_RE.fullmatch(t.strip())
            ):
                s.extract()
            elif _INLINE_RE.search(t):
                s.replace_with(_INLINE_RE.sub(" ", t))
        _strip_promo(body)
        for el in body.find_all(["p", "div", "span"]):
            if not el.get_text(strip=True) and not el.find("img"):
                el.decompose()
        if not body.get_text(strip=True):
            raise LNException(f"No chapter text left after removing nav: {chapter.url}")
        chapter.body = self.cleaner.extract_contents(body)
        return
