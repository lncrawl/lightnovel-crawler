"""Shared base for Vite/React single-page sites whose data lives in Supabase.

These sites serve an empty HTML shell and fetch everything from a Supabase
project (PostgREST tables and RPCs) with the project's public *anon* key.
The project URL and that key are shipped to every visitor inside the site's
JavaScript bundle, so the base reads them at runtime from the bundles.

Subclasses implement ``search`` and ``read_novel``, and can change
``chapter_table`` / ``body_column`` for the default ``download_chapter``. The
default reads ``chapter_table.body_column`` by the row id kept in the chapter's
``chapter_id`` extra.
"""

import base64
from datetime import datetime
from html import escape
import json
import logging
import re
from typing import Any, Dict, Iterable, List, Optional, Tuple
from urllib.parse import quote, urlparse

from ..core import Chapter, CrawlerTemplate, NovelStatus
from ..exceptions import LNException

logger = logging.getLogger(__name__)

_JWT_RE = re.compile(r"eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}")
_PUBLISHABLE_RE = re.compile(r"sb_publishable_[A-Za-z0-9_\-]{20,}")
_PROJECT_RE = re.compile(r"https://([a-z0-9]{10,30})\.supabase\.co")
_BUNDLE_RE = re.compile(r"/assets/[^/?#\"']+\.js")
_MAX_BUNDLES = 3
_MAX_PAGES = 100
_PAGE_SIZE = 1000


def _jwt_claims(token: str) -> Optional[Dict[str, Any]]:
    """Payload of a JWT, without verifying it (only reads ``role``/``ref``)."""
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        claims = json.loads(base64.urlsafe_b64decode(payload))
        return claims if isinstance(claims, dict) else None
    except Exception:
        return None


class SupabaseSPATemplate(CrawlerTemplate):
    is_template = True

    #: PostgREST table that holds chapter bodies, and the HTML column in it
    chapter_table = "chapters"
    body_column = "content"

    #: filled by :meth:`_discover_supabase`
    supabase_url = ""
    anon_key = ""

    def initialize(self) -> None:
        self._discover_supabase()

    # -- runtime key discovery --------------------------------------- #

    def _discover_supabase(self) -> None:
        if self.anon_key:
            return
        home_url = self.scraper.origin.rstrip("/") + "/"
        soup = self.scraper.get_soup(home_url)
        bundles: List[str] = []
        for tag in soup.select("script[src]"):
            src = str(tag.get("src") or "")
            if _BUNDLE_RE.search(src):
                bundles.append(self.absolute_url(src))
        bundles.sort(key=lambda u: "/index-" not in u)
        for url in bundles[:_MAX_BUNDLES]:
            found = self._keys_in_bundle(self.scraper.get(url).text)
            if found:
                self.supabase_url, self.anon_key = found
                logger.debug(f"Supabase project and anon key read from {url}")
                return
        raise LNException("No Supabase project URL and anon key found in the site bundles")

    @staticmethod
    def _keys_in_bundle(text: str) -> Optional[Tuple[str, str]]:
        projects: Dict[str, str] = {}
        for m in _PROJECT_RE.finditer(text):
            projects.setdefault(m.group(1), m.group(0))
        for token in _JWT_RE.findall(text):
            claims = _jwt_claims(token) or {}
            if claims.get("role") != "anon":
                continue
            ref = str(claims.get("ref") or "")
            if ref:
                url = projects.get(ref)
            else:
                url = next(iter(projects.values())) if len(projects) == 1 else None
            if url:
                return url, token
        publishable = _PUBLISHABLE_RE.search(text)
        if publishable and len(projects) == 1:
            return next(iter(projects.values())), publishable.group(0)
        return None

    def _ensure_supabase(self) -> None:
        if not self.anon_key:
            self._discover_supabase()

    def _api_root(self) -> str:
        self._ensure_supabase()
        return f"{self.supabase_url}/rest/v1/"

    def _auth_headers(self) -> Dict[str, str]:
        self._ensure_supabase()
        return {"apikey": self.anon_key, "Authorization": f"Bearer {self.anon_key}"}

    # -- PostgREST / RPC ---------------------------------------------- #

    def rest(self, table: str, query: str) -> List[Dict[str, Any]]:
        """One GET on ``/rest/v1/<table>?<query>``; ``[]`` for a non-list reply."""
        data = self.scraper.get_json(
            f"{self._api_root()}{table}?{query}", headers=self._auth_headers()
        )
        return data if isinstance(data, list) else []

    def rest_all(self, table: str, query: str) -> List[Dict[str, Any]]:
        """All rows of ``table`` for ``query``, paged until an empty page."""
        rows: List[Dict[str, Any]] = []
        for _ in range(_MAX_PAGES):
            chunk = self.rest(table, f"{query}&limit={_PAGE_SIZE}&offset={len(rows)}")
            if not chunk:
                break
            rows += chunk
        else:
            logger.warning(f"{table}: paging stopped at {len(rows)} rows")
        return rows

    def rpc(self, name: str, body: Dict[str, Any]) -> Any:
        response = self.scraper.post(
            f"{self._api_root()}rpc/{name}",
            json=body,
            headers=self._auth_headers(),
        )
        return response.json()

    # -- chapter bodies ----------------------------------------------- #

    def html_body(self, html: str) -> str:
        if "<" not in html:  # plain text: one paragraph per line
            html = "".join(
                f"<p>{escape(line.strip())}</p>" for line in html.split("\n") if line.strip()
            )
        soup = self.scraper.make_soup(html)
        return self.cleaner.extract_contents(soup.body if soup.body else soup)

    @staticmethod
    def chapter_row_id(chapter: Chapter) -> Any:
        row_id = chapter.get("chapter_id")
        if not row_id:
            extra = chapter.get("extra")
            if isinstance(extra, dict):
                row_id = extra.get("chapter_id")
        return row_id

    def download_chapter(self, chapter: Chapter) -> None:
        row_id = self.chapter_row_id(chapter)
        if not row_id:
            raise LNException(f"No chapter id for {chapter.url}")
        rows = self.rest(
            self.chapter_table,
            f"select={self.body_column}&id=eq.{quote(str(row_id))}&limit=1",
        )
        html = str((rows[0].get(self.body_column) if rows else None) or "")
        if not html.strip():
            raise LNException(f"Empty chapter body: {chapter.url}")
        chapter.body = self.html_body(html)

    # -- parsing helpers ---------------------------------------------- #

    def novel_slug(self, url: Optional[str] = None) -> str:
        target = url or self.novel_url
        parts = [p for p in urlparse(target).path.split("/") if p]
        if "novel" in parts and parts.index("novel") + 1 < len(parts):
            return parts[parts.index("novel") + 1]
        raise LNException(f"No novel slug in {target}")

    @staticmethod
    def parse_status(value: Any) -> NovelStatus:
        text = str(value or "").strip().lower()
        if "complet" in text or "finished" in text:
            return NovelStatus.completed
        if "hiatus" in text:
            return NovelStatus.hiatus
        if "ongoing" in text:
            return NovelStatus.ongoing
        return NovelStatus.unknown

    @staticmethod
    def parse_time(value: Any) -> Optional[datetime]:
        if not value:
            return None
        try:
            return datetime.fromisoformat(str(value))
        except ValueError:
            return None

    @staticmethod
    def clean_list(values: Iterable[Any]) -> List[str]:
        out: List[str] = []
        for v in values:
            text = str(v or "").strip()
            if text and text not in out:
                out.append(text)
        return out
