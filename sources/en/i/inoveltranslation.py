"""Inove Translation (inoveltranslation.com): Next.js front end on a Payload CMS REST API.

- Catalog: /api/novels (paged; depth=1 expands author, tags and cover). Drafts are skipped.
- Chapters: /api/chapters?where[novel][equals]=<id>. Tier-locked chapters (non-null "tier")
  and drafts are skipped and counted. Chapter numbers restart in each volume, so the
  reading order sorts by (volume, chapter).
- Bodies: the REST API omits chapter content. The chapter page's RSC payload carries it as
  a Lexical rich-text tree under "chapter": {"content": {"root": ...}}.
- Translators: only on the novel page ("Staff" label; the users API answers 403).
- Search: server-side Payload "like" filter on title and originalTitle.
- Volumes: the site labels them only "Volume: N", so they are titled "Volume N".
"""

import html
import json
import logging
import re
from typing import Any, Dict, List, Optional
from urllib.parse import quote

from lncrawl.core import (
    Chapter,
    CrawlerTemplate,
    Novel,
    NovelStatus,
    SearchResult,
)
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

_SITE = "https://inoveltranslation.com"
_API = _SITE + "/api"
_PAGE_LIMIT = 500
_MAX_PAGES = 20
_STATUS = {
    "ongoing": NovelStatus.ongoing.value,
    "completed": NovelStatus.completed.value,
    "hiatus": NovelStatus.hiatus.value,
}

_LEXICAL_BLOCKS = {"paragraph", "heading", "quote"}
_LEXICAL_CONTAINERS = {"root", "list", "listitem"}
_RSC_PUSH = re.compile(r'self\.__next_f\.push\(\[\d+,"((?:\\.|[^"\\])*)"\]\)')


def _rsc_payload(html_text: str) -> str:
    parts: List[str] = []
    for raw in _RSC_PUSH.findall(html_text):
        try:
            parts.append(json.loads(f'"{raw}"'))
        except ValueError:
            continue
    return "".join(parts)


def _balanced_end(text: str, start: int) -> int:
    depth = 0
    in_string = False
    escaped = False
    for index in range(start, len(text)):
        char = text[index]
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char in "{[":
            depth += 1
        elif char in "}]":
            depth -= 1
            if depth == 0:
                return index + 1
    return -1


def _rsc_value(payload: str, marker: str) -> Any:
    index = payload.find(marker)
    if index < 0:
        return None
    start = index + len(marker) - 1
    end = _balanced_end(payload, start)
    if end < 0:
        return None
    try:
        return json.loads(payload[start:end])
    except ValueError:
        return None


def _lexical_text(node: Any) -> str:
    if not isinstance(node, dict):
        return ""
    kind = node.get("type")
    if kind == "text":
        return node.get("text") or ""
    if kind == "linebreak":
        return "\n"
    return "".join(_lexical_text(c) for c in node.get("children") or [])


def _lexical_paragraphs(tree: Any) -> List[str]:
    """Plain text of each block in a Lexical rich-text tree (images and embeds are skipped)."""
    out: List[str] = []

    def walk(nodes: Any) -> None:
        for n in nodes or []:
            if not isinstance(n, dict):
                continue
            if n.get("type") in _LEXICAL_BLOCKS:
                text = _lexical_text(n).strip()
                if text:
                    out.append(text)
            elif n.get("type") in _LEXICAL_CONTAINERS:
                walk(n.get("children"))

    root = tree.get("root", tree) if isinstance(tree, dict) else None
    walk(root.get("children") if isinstance(root, dict) else None)
    return out


def _paragraphs_html(paras: List[str]) -> str:
    return "".join(
        "<p>" + html.escape(t, quote=False).replace("\n", "<br>") + "</p>" for t in paras
    )


def _novel_id(url: str) -> str:
    return url.rstrip("/").rsplit("/", 1)[-1]


class InoveTranslationCrawler(CrawlerTemplate):
    base_url = ["https://inoveltranslation.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    # ---- API helpers -------------------------------------------------

    def _paged(self, collection: str, query: str) -> List[Dict[str, Any]]:
        docs: List[Dict[str, Any]] = []
        for page in range(1, _MAX_PAGES + 1):
            url = f"{_API}/{collection}?limit={_PAGE_LIMIT}&page={page}&{query}"
            data = self.scraper.get_json(url)
            docs.extend(data.get("docs") or [])
            if not data.get("hasNextPage"):
                break
        return docs

    def _catalog(self, query: str = "") -> List[Dict[str, Any]]:
        docs = self._paged("novels", "depth=1&" + query if query else "depth=1")
        return [d for d in docs if d.get("_status", "published") == "published"]

    def _novel_url(self, nid: str) -> str:
        return f"{_SITE}/novels/{nid}"

    def _cover(self, doc: Dict[str, Any]) -> Optional[str]:
        url = (doc.get("cover") or {}).get("url")
        return self.absolute_url(url, _SITE + "/") if url else None

    def _search_result(self, doc: Dict[str, Any]) -> SearchResult:
        return SearchResult(
            title=(doc.get("title") or "").strip(),
            url=self._novel_url(doc["id"]),
            info=(doc.get("publication") or "").capitalize() or "",
            cover=self._cover(doc),
        )

    # ---- listings ----------------------------------------------------

    def search(self, query: str) -> List[SearchResult]:
        q = quote(query.strip(), safe="")
        if not q:
            return []
        docs = self._catalog(f"where[or][0][title][like]={q}&where[or][1][originalTitle][like]={q}")
        return [self._search_result(d) for d in docs[:50]]

    # ---- novel page --------------------------------------------------

    def _staff(self, nid: str) -> List[str]:
        """Translator names from the novel page's "Staff" label (the API only has user ids)."""
        soup = self.scraper.get_soup(self._novel_url(nid))
        for dt in soup.find_all("dt"):
            label = dt.get_text(" ", strip=True).rstrip(":").strip().lower()
            dd = dt.next_sibling
            while dd and dd.name != "dd":
                dd = dd.next_sibling
            if label == "staff" and dd:
                text = dd.get_text(" ", strip=True)
                return [s.strip() for s in text.split(",") if s.strip()]
        return []

    def _chapters(self, nid: str) -> List[Dict[str, Any]]:
        raw: List[Dict[str, Any]] = []
        for page in range(1, _MAX_PAGES + 1):
            url = (
                f"{_API}/chapters?where[novel][equals]={nid}&sort=chapter&depth=0"
                f"&limit={_PAGE_LIMIT}&page={page}"
            )
            data = self.scraper.get_json(url)
            raw.extend(data.get("docs") or [])
            if not data.get("hasNextPage"):
                break

        locked = drafts = 0
        keep: List[Dict[str, Any]] = []
        for c in raw:
            if c.get("tier"):
                locked += 1
            elif c.get("_status", "published") != "published":
                drafts += 1
            else:
                keep.append(c)
        if locked or drafts:
            logger.info(
                "%s: skipped %d tier-locked and %d draft chapters",
                nid,
                locked,
                drafts,
            )
        # chapter numbers restart in each volume, so sort on both (stable for ties)
        keep.sort(key=lambda c: (c.get("volume") or 0, c.get("chapter") or 0))
        return keep

    def read_novel(self, novel: Novel) -> None:
        nid = _novel_id(novel.url)
        docs = self._catalog(f"where[id][equals]={nid}")
        if not docs:
            raise LNException(f"Novel not found: {nid}")
        doc = docs[0]

        novel.title = (doc.get("title") or "").strip()
        author = doc.get("author")
        if isinstance(author, dict) and author.get("name"):
            novel.author = author["name"].strip()
        novel.cover_url = self._cover(doc) or ""
        novel.synopsis = "\n".join(_lexical_paragraphs(doc.get("sypnosis")))
        novel.tags = [
            t["name"].strip()
            for t in doc.get("tags") or []
            if isinstance(t, dict) and t.get("name")
        ]
        if doc.get("originalTitle"):
            novel.alternative_titles = [doc["originalTitle"].strip()]
        novel.status = _STATUS.get(str(doc.get("publication") or ""), NovelStatus.unknown.value)
        novel.translators = self._staff(nid)

        vol_ids: Dict[Any, int] = {}
        for c in self._chapters(nid):
            key = c.get("volume")
            if key is not None and key not in vol_ids:
                vid = len(novel.volumes) + 1
                vol_ids[key] = vid
                novel.add_volume(id=vid, title=f"Volume {key}")
            vid = vol_ids.get(key) if key is not None else None
            novel.add_chapter(
                url=f"{_SITE}/chapters/{c['id']}",
                title=(c.get("title") or "").strip(),
                volume=vid,
            )
        logger.info(
            "%s: %d chapters in %d volumes",
            nid,
            len(novel.chapters),
            len(novel.volumes),
        )

    # ---- chapter body ------------------------------------------------

    def download_chapter(self, chapter: Chapter) -> None:
        text = _rsc_payload(self.scraper.get(chapter.url).text)
        obj = _rsc_value(text, '"chapter":{')
        if not isinstance(obj, dict):
            raise LNException(f"Chapter payload not found: {chapter.url}")
        paras = _lexical_paragraphs(obj.get("content"))
        if isinstance(obj.get("notes"), dict):
            paras += _lexical_paragraphs(obj["notes"])
        if not paras:
            raise LNException(f"Empty chapter body: {chapter.url}")
        chapter.body = _paragraphs_html(paras)
