"""AkuTranslations (akutranslations.com) - Next.js front end over a JSON API.

The pages are Next.js apps whose data is served by the site's own API, so the
source reads that API directly:

- catalog: ``/api/novel?page=N&limit=100&includeCount=1``. There is no search
  endpoint, so ``search`` filters the catalog locally (title, original
  title, author);
- novel: ``/api/novel/<id>`` (title, cover as a data URI, synopsis, author,
  original-script title, status);
- chapters: ``/api/novel/<id>/chapters?page=N&limit=100&order=asc``. Each entry
  carries ``isPublished``, ``isPaid`` and ``isPaidRestricted``;
- body: ``/api/novel/<id>/chapter/<cid>``, ``content`` as plain text
  (blank-line separated paragraphs) or as HTML.

Paywall: sold chapters have their body withheld. They are not read and are
counted in the log, per novel. A novel that is mostly locked stays listed with
its free chapters.

Off-site hosted chapters are not read: when a novel has moved to another
site, its remaining chapters are not fetched from here. Lines that point to
another site, sign-offs, site credits and review requests are removed from
bodies; translator and editor credits are recorded as the novel's translators
and editors. Translator notes are kept.
"""

from html import escape
import logging
import re
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

from lncrawl.core import (
    Chapter,
    CrawlerTemplate,
    Novel,
    NovelStatus,
    PageSoup,
    SearchResult,
)
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

_MAX_PAGES = 50
_NOVEL_ID_RE = re.compile(r"/novel/([^/?#]+)")
_CHAPTER_IDS_RE = re.compile(r"/novel/([^/?#]+)/chapter/([^/?#]+)")
_HTML_TAG_RE = re.compile(
    r"<(?:p|div|br|img|h[1-6]|span|strong|em|i|b|blockquote)\b", re.IGNORECASE
)
_DATA_IMG_RE = re.compile(r"^data:", re.IGNORECASE)

# "Translated by X", "Editor: X", "TL: X", "Proofread by X" ...
_CREDIT_RE = re.compile(
    r"^\s*(?P<role>translators?|translated|translation|tl|editors?|edited|editing|"
    r"proof-?read(?:er)?|typeset(?:ter)?|cleaned)\s*(?::|\bby\b)\s*(?P<name>.+)$",
    re.IGNORECASE,
)
# "This chapter was brought to you by X", "This chapter is translated by X" ...
_CREDIT_BROUGHT_RE = re.compile(
    r"^\s*this chapter (?:was|is) (?P<role>brought to you by|translated by|edited by|"
    r"made possible by)\s+(?P<name>.+)$",
    re.IGNORECASE,
)
_EDITOR_ROLE_RE = re.compile(r"edit|proof|typeset|clean", re.IGNORECASE)

# First block of a body that repeats the chapter heading (the title is already
# the chapter's title, so the heading would be a duplicate).
_HEAD_RE = re.compile(r"^(?:chapter|volume)\s*\d+(?:\.\d+)?\b.{0,150}$", re.IGNORECASE)

# Lines that point elsewhere, ask for reviews or open a sign-off.
_LINK_RE = re.compile(r"https?://|www\.|\b(?:patreon|ko-?fi|discord|paypal)\b", re.IGNORECASE)
_REVIEW_RE = re.compile(
    r"\b(?:five|5)-star\b|\b(?:leave|give) (?:us |me )?(?:a )?(?:review|rating)s?\b|"
    r"\bplease (?:review|rate)\b",
    re.IGNORECASE,
)
_SIGNOFF_RE = re.compile(
    r"^\s*(?:sincerely|yours truly|your host|until next time|bringing you the latest|"
    r"thanks for reading|read (?:at|on)\b|find (?:us|the original)\b|follow us\b)",
    re.IGNORECASE,
)
_SITE_CREDIT_RE = re.compile(r"translat|group|team|staff|host|sincerely", re.IGNORECASE)
_MAX_WATERMARK_LEN = 300
_MAX_HEAD_LEN = 160

_STATUS = {
    "ongoing": NovelStatus.ongoing.value,
    "completed": NovelStatus.completed.value,
    "hiatus": NovelStatus.hiatus.value,
    "cancelled": NovelStatus.cancelled.value,
    "canceled": NovelStatus.cancelled.value,
}


class AkuTranslationsCrawler(CrawlerTemplate):
    base_url = ["https://akutranslations.com/"]
    language = "en"
    has_mtl = False
    can_search = True
    request_rate_limit = 1

    @property
    def _home(self) -> str:
        return self.scraper.origin.rstrip("/") + "/"

    def initialize(self) -> None:
        self._novel: Optional[Novel] = None

    @property
    def api(self) -> str:
        return f"{self._home}api/novel"

    @property
    def _brand(self) -> str:
        host = urlparse(self._home).hostname or ""
        return host.split(".")[0].lower()

    # -- catalog ------------------------------------------------------- #

    def _catalog(self) -> List[Dict[str, Any]]:
        items: List[Dict[str, Any]] = []
        for page in range(1, _MAX_PAGES + 1):
            data = self.scraper.get_json(f"{self.api}?page={page}&limit=100&includeCount=1")
            if not isinstance(data, dict):
                break
            items += [n for n in data.get("novels") or [] if n.get("id")]
            if not (data.get("pagination") or {}).get("hasNext"):
                break
        if not items:
            raise LNException("AkuTranslations catalog is empty")
        return items

    def _novel_result(self, n: Dict[str, Any]) -> SearchResult:
        href = n.get("href") or f"/novel/{n['id']}"
        return SearchResult(
            title=(n.get("title") or "").strip(),
            url=self.absolute_url(href, page_url=self._home),
            info=str(n.get("status") or ""),
            cover=self.absolute_url(n.get("image") or "", page_url=self._home) or None,
        )

    def search(self, query: str) -> List[SearchResult]:
        needle = " ".join((query or "").lower().split())
        if not needle:
            return []
        hits: List[SearchResult] = []
        for n in self._catalog():
            fields = [n.get("title"), n.get("original"), n.get("author")]
            if any(needle in " ".join(str(f or "").lower().split()) for f in fields):
                hits.append(self._novel_result(n))
        return hits[:50]

    # -- novel --------------------------------------------------------- #

    def _novel_id(self, url: str) -> str:
        m = _NOVEL_ID_RE.search(url)
        if not m:
            raise LNException(f"Not a novel URL: {url}")
        return m.group(1)

    def read_novel(self, novel: Novel) -> None:
        self._novel = novel
        nid = self._novel_id(novel.url)
        info = self.scraper.get_json(f"{self.api}/{nid}")
        if not isinstance(info, dict):
            raise LNException(f"No novel data for {novel.url}")

        novel.title = (info.get("title") or "").strip()
        novel.synopsis = (info.get("synopsis") or "").strip()
        author = info.get("author")
        if isinstance(author, list):
            novel.author = ", ".join(str(a).strip() for a in author if a)
        elif author:
            novel.author = str(author).strip()
        original = (info.get("original") or "").strip()
        if original and original != novel.title:
            novel.alternative_titles = [original]
        image = (info.get("image") or "").strip()
        if image:
            novel.cover_url = self.absolute_url(image, page_url=novel.url)
        status = str(info.get("status") or "").strip().lower()
        novel.status = _STATUS.get(status, NovelStatus.unknown.value)

        novel.add_volume(id=1)
        self._read_chapters(nid, novel)
        if not novel.chapters:
            logger.warning(
                "%s: no readable chapters (site lists %s total, %s published)",
                novel.url,
                info.get("totalChapters", "?"),
                info.get("publishedChapters", "?"),
            )

    def _read_chapters(self, nid: str, novel: Novel) -> None:
        raw: List[Dict[str, Any]] = []
        for page in range(1, _MAX_PAGES + 1):
            data = self.scraper.get_json(
                f"{self.api}/{nid}/chapters?page={page}&limit=100&order=asc&sort=chapterNumber"
            )
            if not isinstance(data, dict):
                break
            raw += data.get("chapters") or []
            if not (data.get("pagination") or {}).get("hasNext"):
                break

        locked = 0
        unpublished = 0
        seen = set()
        for ch in raw:
            cid = ch.get("id")
            if not cid or cid in seen:
                continue
            seen.add(cid)
            if ch.get("isPublished") is False:
                unpublished += 1
                continue
            if ch.get("isPaid") or ch.get("isPaidRestricted"):
                locked += 1
                continue
            href = ch.get("href") or f"/novel/{nid}/chapter/{cid}"
            novel.add_chapter(
                id=len(novel.chapters) + 1,
                url=self.absolute_url(href, page_url=self._home),
                title=(ch.get("title") or "").strip(),
                volume=1,
                nid=nid,
                cid=cid,
            )
        if locked or unpublished:
            logger.info(
                "%s: %d locked and %d unpublished chapter(s) skipped; %d readable",
                novel.url,
                locked,
                unpublished,
                len(novel.chapters),
            )

    # -- body ---------------------------------------------------------- #

    def download_chapter(self, chapter: Chapter) -> None:
        nid = str(chapter.get("nid") or "")
        cid = str(chapter.get("cid") or "")
        if not nid:
            nid = self._novel_id(self.novel_url)
        if not cid:
            m = _CHAPTER_IDS_RE.search(chapter.url)
            if not m:
                raise LNException(f"Not a chapter URL: {chapter.url}")
            nid, cid = m.group(1), m.group(2)

        data = self.scraper.get_json(f"{self.api}/{nid}/chapter/{cid}")
        if not isinstance(data, dict):
            raise LNException(f"No chapter data: {chapter.url}")
        if data.get("isPaid") or data.get("isPaidRestricted"):
            raise LNException(f"Locked chapter: {chapter.url}")
        content = data.get("content")
        if not isinstance(content, str) or not content.strip():
            raise LNException(f"Chapter has no body: {chapter.url}")

        html = content if _HTML_TAG_RE.search(content) else _plain_to_html(content)
        root = self.scraper.make_soup(html).body
        self._clean_body(root)
        chapter.body = self.cleaner.extract_contents(root)

    def _clean_body(self, root: PageSoup) -> None:
        for img in root.find_all("img"):
            if _DATA_IMG_RE.match(str(img.get("src") or "")):
                img.decompose()

        blocks = [
            el
            for el in root.find_all(
                ["p", "div", "h1", "h2", "h3", "h4", "h5", "h6", "li", "blockquote"]
            )
            if el.find(["p", "div", "li", "blockquote"]) is None
        ]
        # A leading heading that repeats the chapter title is dropped.
        for el in blocks:
            text = " ".join(el.get_text(" ", strip=True).split())
            if not text:
                continue
            if _HEAD_RE.match(text) and len(text) <= _MAX_HEAD_LEN:
                el.decompose()
            break

        brand = self._brand
        for el in blocks:
            text = " ".join(el.get_text(" ", strip=True).split())
            if not text or len(text) > _MAX_WATERMARK_LEN:
                continue
            credit = _CREDIT_BROUGHT_RE.match(text) or _CREDIT_RE.match(text)
            if credit:
                role = credit.group("role")
                self._record_credit(role, credit.group("name"))
                el.decompose()
                continue
            if _LINK_RE.search(text) or _REVIEW_RE.search(text) or _SIGNOFF_RE.search(text):
                el.decompose()
                continue
            if (
                brand
                and len(text) <= 120
                and brand in text.lower().replace(" ", "")
                and _SITE_CREDIT_RE.search(text)
            ):
                el.decompose()

    def _record_credit(self, role: str, name: str) -> None:
        name = name.strip().rstrip(" .;,")
        # "Zen from Zen Translations": the group is what follows "from".
        if " from " in name.lower():
            name = re.split(r"\s+from\s+", name, flags=re.IGNORECASE)[-1].strip()
        if not name or len(name) > 80:
            return
        novel = getattr(self, "_novel", None)
        if novel is None:
            return
        names = novel.editors if _EDITOR_ROLE_RE.search(role) else novel.translators
        if name not in names:
            names.append(name)


def _plain_to_html(text: str) -> str:
    """Plain-text chapter body to paragraphs (one paragraph per non-blank line)."""
    paras = [p.strip() for p in re.split(r"\r?\n", text) if p.strip()]
    return "".join(f"<p>{escape(p)}</p>" for p in paras)
