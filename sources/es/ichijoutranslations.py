"""ichijoutranslations.com — Spanish translations over a JSON API."""

from html import escape
import logging
import re
from typing import Any, Dict, Iterable, List
from urllib.parse import quote_plus, unquote, urlparse

from lncrawl.core import Chapter, CrawlerTemplate, Novel, SearchResult
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

API = "https://api.ichijoutranslations.com/api"
SITE = "https://ichijoutranslations.com"
NOVEL_TYPES = {"light_novel", "web_novel"}
STATUS_MAP = {
    "in-translation": "Ongoing",
    "on-broadcast": "Ongoing",
    "unconfirmed-volume": "Ongoing",
    "vol-confirm": "Ongoing",
    "finalized": "Completed",
}


def _text(node: Any) -> str:
    return node if isinstance(node, str) else ""


class IchijouTranslationsCrawler(CrawlerTemplate):
    base_url = [
        "https://ichijoutranslations.com/",
        "https://www.ichijoutranslations.com/",
    ]
    language = "es"
    can_search = True
    request_rate_limit = 1

    def _api(self, path: str) -> Dict[str, Any]:
        data = self.scraper.get_json(f"{API}{path}")
        return data if isinstance(data, dict) else {}

    def _work_url(self, work: Dict[str, Any]) -> str:
        return f"{SITE}/obras/{work['id']}-{work['slug']}"

    def _is_novel(self, work: Dict[str, Any]) -> bool:
        return (work.get("type") or {}).get("code") in NOVEL_TYPES and not work.get("isPrivate")

    def _catalog_page(self, page: int, limit: int = 100, search: str = "") -> Dict[str, Any]:
        q = f"&search={quote_plus(search)}" if search else ""
        payload = self._api(
            f"/home/works-catalog?page={page}&limit={limit}&sortBy=title&sortOrder=ASC{q}"
        )
        data = payload.get("data")
        return data if isinstance(data, dict) else {}

    def _volumes(self, work_id: int) -> List[Dict[str, Any]]:
        content = self._api(
            f"/home/getContentWork/work/{work_id}?mode=chapter&page=1&limit=100"
        ).get("data")
        if not isinstance(content, dict):
            return []
        volumes = content.get("volumes")
        return volumes if isinstance(volumes, list) else []

    def search(self, query: str) -> Iterable[SearchResult]:
        data = self._catalog_page(1, limit=50, search=query)
        results: List[SearchResult] = []
        for work in data.get("data") or []:
            if not self._is_novel(work):
                continue
            chapters = sum(len(v.get("chapters") or []) for v in self._volumes(work["id"]))
            if chapters == 0:
                continue
            status = (work.get("publicationStatus") or {}).get("name")
            info = f"{chapters} chapters"
            if status:
                info = f"{status}, {info}"
            results.append(
                SearchResult(
                    title=(work.get("title") or "").strip(),
                    url=self._work_url(work),
                    info=info,
                )
            )
        return results

    def read_novel(self, novel: Novel) -> None:
        novel.language = novel.language or self.language
        slug_path = unquote(urlparse(self.absolute_url(novel.url)).path.rstrip("/").split("/")[-1])
        match = re.match(r"^(\d+)", slug_path)
        if not match:
            raise LNException(f"No work id in URL: {novel.url}")
        work_id = int(match.group(1))

        work_payload = self._api(f"/home/works/{work_id}")
        work = work_payload.get("data")
        if not isinstance(work, dict):
            raise LNException(f"Work not found: {work_id}")
        novel.title = work.get("title") or ""
        novel.synopsis = (work.get("synopsis") or "").replace("\r\n", "\n").strip()

        status = (work.get("publicationStatus") or {}).get("code")
        if status in STATUS_MAP:
            novel.status = STATUS_MAP[status]
        elif status and ("pause" in status or "hiatus" in status):
            novel.status = "Hiatus"

        for img in work.get("workImages") or []:
            if img.get("imageTypeCode") == "cover" and img.get("imageUrl"):
                novel.cover_url = img["imageUrl"]
                break

        volumes = self._volumes(work_id)
        vol_no = 0
        for vol in sorted(volumes, key=lambda v: v.get("orderIndex") or 0):
            chapters = vol.get("chapters") or []
            if not chapters:
                continue
            vol_no += 1
            volume = novel.add_volume(title=(vol.get("title") or "").strip() or f"Volumen {vol_no}")
            for item in sorted(chapters, key=lambda x: x.get("orderIndex") or 0):
                novel.add_chapter(
                    url=f"{API}/home/{item['id']}/reader",
                    title=(item.get("title") or "").strip(),
                    volume=volume.id,
                )

        if not novel.chapters:
            raise LNException(f"No chapters listed for work {work_id}")

    def download_chapter(self, chapter: Chapter) -> None:
        url = self.absolute_url(chapter.url)
        response = self.scraper.get(url)
        if response.status_code != 200:
            raise LNException(f"Chapter not served ({response.status_code}): {url}")
        doc = (response.json().get("data") or {}).get("content") or {}
        html = self._tiptap_to_html(doc)
        if not html.strip():
            raise LNException(f"Empty chapter body: {url}")
        chapter.body = html

    def _tiptap_to_html(self, node: Dict[str, Any]) -> str:
        kind = node.get("type")
        children = "".join(self._tiptap_to_html(c) for c in node.get("content") or [])
        if kind == "doc":
            return children
        if kind == "text":
            out = escape(_text(node.get("text")), quote=False)
            for mark in node.get("marks") or []:
                if mark.get("type") == "bold":
                    out = f"<strong>{out}</strong>"
                elif mark.get("type") == "italic":
                    out = f"<em>{out}</em>"
            return out
        if kind == "paragraph":
            return f"<p>{children}</p>" if children.strip() else ""
        if kind == "heading":
            level = min(max(int((node.get("attrs") or {}).get("level") or 2), 1), 6)
            return f"<h{level}>{children}</h{level}>"
        if kind == "hardBreak":
            return "<br/>"
        if kind == "blockquote":
            return f"<blockquote>{children}</blockquote>"
        if kind == "horizontalRule":
            return "<hr/>"
        if kind in ("bulletList", "orderedList"):
            tag = "ul" if kind == "bulletList" else "ol"
            return f"<{tag}>{children}</{tag}>"
        if kind == "listItem":
            return f"<li>{children}</li>"
        if kind in ("inlineImage", "image"):
            attrs = node.get("attrs") or {}
            urls = attrs.get("urls") or {}
            src = urls.get("original") or attrs.get("src") or ""
            if not src:
                return ""
            return f'<p><img src="{escape(src, quote=True)}"/></p>'
        return children
