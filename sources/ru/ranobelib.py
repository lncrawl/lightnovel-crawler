"""ranobelib.me — RanobeLIB, Russian library of human-translated novels.

Uses the JSON API at ``api.cdnlibs.org/api`` (the one the SPA calls). Every
request must send ``Site-Id: 3`` (site 3 is the ranobe site). With browser
impersonation (curl_cffi, via the base Scraper) the API answers without a
login: search, details, chapter lists and chapter bodies are public.

Chapter bodies come either as an HTML string or as a ProseMirror document;
both are turned into plain HTML paragraphs. The genre/tag listing endpoints
require login, so genres and tags are collected per novel instead.
"""

from html import escape
import logging
import os
from pathlib import Path
import re
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple
from urllib.parse import urlparse

from lncrawl.core import (
    Chapter,
    CrawlerTemplate,
    Novel,
    NovelStatus,
    SearchResult,
    Volume,
)
from lncrawl.exceptions import LNException
from lncrawl.utils.file_tools import atomic_write

logger = logging.getLogger(__name__)

API = "https://api.cdnlibs.org/api"
SITE_ID = 3

# Extra detail fields the front-end requests. Others (name, rus_name, cover,
# status, slug_url, ageRestriction, ...) come back by default.
DETAIL_FIELDS = [
    "summary",
    "genres",
    "tags",
    "releaseDate",
    "status_id",
    "chap_count",
    "authors",
    "artists",
    "otherNames",
    "publisher",
    "franchise",
    "metadata",
    "teams",
]


def _as_int(value: Any) -> Optional[int]:
    try:
        return int(float(str(value)))
    except (TypeError, ValueError):
        return None


def _unique(values: Iterable[Any]) -> List[str]:
    seen: Set[str] = set()
    result: List[str] = []
    for value in values:
        text = str(value or "").strip()
        if text and text not in seen:
            seen.add(text)
            result.append(text)
    return result


def _status(status: Any) -> str:
    label = str((status or {}).get("label") or "").lower()
    if "заверш" in label:
        return NovelStatus.completed.value
    if "онгоинг" in label or "выпуска" in label:
        return NovelStatus.ongoing.value
    if "приостанов" in label or "прекращ" in label:
        return NovelStatus.hiatus.value
    return NovelStatus.unknown.value


def _pm_inline_text(node: Any) -> str:
    if not isinstance(node, dict):
        return ""
    if node.get("type") == "text":
        return str(node.get("text") or "")
    if node.get("type") == "hardBreak":
        return "\n"
    return "".join(_pm_inline_text(c) for c in node.get("content") or [])


def _summary_text(summary: Any) -> str:
    if isinstance(summary, str):
        return summary.strip()
    if not isinstance(summary, dict):
        return ""
    paragraphs = [_pm_inline_text(b).strip() for b in summary.get("content") or []]
    return "\n".join(p for p in paragraphs if p)


def _pm_inline_html(node: Any) -> str:
    if not isinstance(node, dict):
        return ""
    kind = node.get("type")
    if kind == "text":
        text = escape(str(node.get("text") or ""))
        for mark in node.get("marks") or []:
            mark_type = (mark or {}).get("type")
            if mark_type in ("bold", "strong"):
                text = f"<b>{text}</b>"
            elif mark_type in ("italic", "em"):
                text = f"<i>{text}</i>"
        return text
    if kind == "hardBreak":
        return "<br>"
    return "".join(_pm_inline_html(c) for c in node.get("content") or [])


def _pm_block_html(node: Any) -> str:
    if not isinstance(node, dict):
        return ""
    kind = node.get("type")
    inner = node.get("content") or []
    if kind == "paragraph":
        text = "".join(_pm_inline_html(c) for c in inner)
        return f"<p>{text}</p>" if text.strip() else ""
    if kind == "heading":
        level = _as_int((node.get("attrs") or {}).get("level")) or 2
        level = min(max(level, 1), 6)
        text = "".join(_pm_inline_html(c) for c in inner)
        return f"<h{level}>{text}</h{level}>"
    if kind == "horizontalRule":
        return "<hr>"
    if kind == "blockquote":
        return "<blockquote>" + "".join(_pm_block_html(c) for c in inner) + "</blockquote>"
    if kind in ("bulletList", "orderedList"):
        tag = "ul" if kind == "bulletList" else "ol"
        items = "".join(
            "<li>" + "".join(_pm_block_html(b) for b in (item or {}).get("content") or []) + "</li>"
            for item in inner
        )
        return f"<{tag}>{items}</{tag}>"
    # Unknown container: keep its children so text is not lost.
    return "".join(_pm_block_html(c) for c in inner)


class RanobeLibMeCrawler(CrawlerTemplate):
    base_url = "https://ranobelib.me/"
    language = "ru"
    has_mtl = False
    request_rate_limit = 0.99
    can_search = True

    # -- API helpers --------------------------------------------------- #

    def _home(self) -> str:
        return self.scraper.origin.rstrip("/") + "/"

    def _api_get(self, path: str, params: Optional[List[Tuple[str, Any]]] = None) -> Any:
        headers = {"Site-Id": str(SITE_ID)}
        return self.scraper.get_json(API + path, headers=headers, params=params)

    def _novel_page_url(self, item: Dict[str, Any]) -> str:
        return f"{self._home()}ru/book/{item.get('slug_url') or item.get('slug')}"

    def _to_search_result(self, item: Dict[str, Any]) -> SearchResult:
        title = item.get("rus_name") or item.get("name") or item.get("eng_name") or ""
        parts: List[str] = []
        status = (item.get("status") or {}).get("label")
        if status:
            parts.append(f"Статус: {status}")
        rating = (item.get("rating") or {}).get("averageFormated")
        if rating:
            parts.append(f"Рейтинг: {rating}")
        cover = (item.get("cover") or {}).get("default") or ""
        return SearchResult(
            title=title,
            url=self._novel_page_url(item),
            info=" · ".join(parts),
            cover=self.absolute_url(cover) if cover else "",
        )

    @staticmethod
    def _slug_from_url(url: str) -> str:
        parts = [p for p in urlparse(url).path.split("/") if p]
        if "book" in parts and parts.index("book") + 1 < len(parts):
            segment = parts[parts.index("book") + 1]
        else:
            segment = parts[-1] if parts else ""
        # Canonical page URLs are "<id>--<slug>"; the API wants the bare slug.
        return re.sub(r"^\d+--", "", segment)

    # -- search -------------------------------------------------------- #

    def search(self, query: str) -> List[SearchResult]:
        results: List[SearchResult] = []
        for page in range(1, 11):
            data = self._api_get("/manga", [("site_id[]", SITE_ID), ("q", query), ("page", page)])
            items = data.get("data") or []
            results.extend(self._to_search_result(i) for i in items)
            if not items or not (data.get("meta") or {}).get("has_next_page"):
                break
        return results

    # -- novel info ---------------------------------------------------- #

    def read_novel(self, novel: Novel) -> None:
        slug = self._slug_from_url(novel.url)
        detail = self._api_get(f"/manga/{slug}", [("fields[]", f) for f in DETAIL_FIELDS])["data"]

        title = detail.get("rus_name") or detail.get("name") or ""
        novel.title = title
        cover = (detail.get("cover") or {}).get("default") or ""
        novel.cover_url = self.absolute_url(cover) if cover else ""

        people = (detail.get("authors") or []) + (detail.get("artists") or [])
        novel.author = ", ".join(_unique(p.get("rus_name") or p.get("name") for p in people))
        novel.synopsis = _summary_text(detail.get("summary"))
        novel.tags = _unique(
            [g.get("name") for g in detail.get("genres") or []]
            + [t.get("name") for t in detail.get("tags") or []]
        )
        novel.alternative_titles = [
            t
            for t in _unique(
                [detail.get("eng_name"), detail.get("name")] + list(detail.get("otherNames") or [])
            )
            if t != title
        ]
        novel.status = _status(detail.get("status"))
        novel.translators = _unique(t.get("name") for t in detail.get("teams") or [])

        canonical = detail.get("slug_url") or slug
        base = f"{self._home()}ru/book/{canonical}"
        raw = self._api_get(f"/manga/{slug}/chapters")["data"]

        volumes: Set[int] = set()
        seen: Set[str] = set()
        for item in sorted(raw, key=lambda c: _as_int(c.get("index")) or 0):
            number = str(item.get("number") or "")
            volume_raw = str(item.get("volume") or "")
            if not number or not volume_raw:
                continue
            url = f"{base}/read/v{volume_raw}/c{number}"
            if url in seen:
                continue
            seen.add(url)

            volume = _as_int(volume_raw)
            name = (item.get("name") or "").strip()
            branches = item.get("branches") or []
            novel.add_chapter(
                url=url,
                title=name,
                volume=volume,
                api_slug=slug,
                api_volume=volume_raw,
                api_number=number,
                branch_id=branches[0].get("branch_id") if branches else None,
            )
            if volume:
                volumes.add(volume)

        novel.volumes = [Volume(id=v, title=f"Том {v}") for v in sorted(volumes)]
        logger.info("RanobeLIB: %d chapters, %d volumes", len(novel.chapters), len(volumes))

    # -- chapter body -------------------------------------------------- #

    def download_chapter(self, chapter: Chapter) -> None:
        params = [
            ("number", getattr(chapter, "api_number", "")),
            ("volume", getattr(chapter, "api_volume", "")),
        ]
        branch_id = getattr(chapter, "branch_id", None)
        if branch_id:
            params.append(("branch_id", branch_id))

        data = (
            self._api_get(f"/manga/{getattr(chapter, 'api_slug', '')}/chapter", params).get("data")
            or {}
        )
        content = data.get("content")
        if isinstance(content, str):
            chapter.body = content
            return
        if isinstance(content, dict):
            chapter.body = "".join(_pm_block_html(b) for b in content.get("content") or [])
            return
        chapter.body = ""

    # -- images -------------------------------------------------------- #

    def download_image(self, url: str, output_file: Path) -> None:
        # cover.imglib.info answers 403 unless the request names the site.
        if not url:
            raise LNException("URL is missing")
        if output_file.is_file():
            os.utime(output_file)
            return
        img = self.scraper.get_image(url, headers={"Referer": self._home()})
        if img.mode not in ("L", "RGB", "YCbCr", "RGBX"):
            if img.mode == "RGBa":
                img = img.convert("RGBA").convert("RGB")
            else:
                img = img.convert("RGB")
        with atomic_write(output_file) as tmp:
            img.save(tmp, "JPEG", optimized=True)
