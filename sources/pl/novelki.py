"""novelki.pl - Polish web novel platform (JSON API).

The site's own Laravel API backs search, novel details and chapter bodies.
Authentication uses a Laravel Sanctum bearer token obtained from the CSRF
cookie and ``POST /api/login``.
"""

import logging
import re
from typing import Any, Dict, Iterable, Optional
from urllib.parse import quote, unquote

from lncrawl.core import Chapter, CrawlerTemplate, Novel, NovelStatus, SearchResult, Volume
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)


class NovelkiCrawler(CrawlerTemplate):
    base_url = ["https://novelki.pl/"]
    language = "pl"
    can_login = True
    can_search = True
    request_rate_limit = 1

    def initialize(self) -> None:
        self._token: Optional[str] = None
        self.scraper.headers["Accept"] = "application/json"
        self.scraper.headers["X-Requested-With"] = "XMLHttpRequest"

    # -- auth ---------------------------------------------------------- #

    def login(self, username_or_email: str, password_or_token: str) -> None:
        if not username_or_email or not password_or_token:
            raise LNException("Missing novelki.pl credentials")
        origin = self.scraper.origin
        # Laravel Sanctum: fetch the CSRF cookie, then echo it back as X-XSRF-TOKEN.
        self.scraper.get(f"{origin}sanctum/csrf-cookie")
        xsrf = unquote(str(self.scraper.cookies.get("XSRF-TOKEN") or ""))
        self.scraper.headers["X-XSRF-TOKEN"] = xsrf
        response = self.scraper.post(
            f"{origin}api/login",
            json={"email": username_or_email, "password": password_or_token},
        )
        try:
            data = response.json()
        except (ValueError, TypeError):
            data = {}
        payload = (data.get("data") or {}) if isinstance(data, dict) else {}
        token = payload.get("token") if isinstance(payload, dict) else None
        if response.status_code != 200 or not token:
            meta = (data.get("_meta") or {}) if isinstance(data, dict) else {}
            raise LNException(
                f"novelki.pl login failed (HTTP {response.status_code}): "
                f"{meta.get('message') or 'no token'}"
            )
        self._token = str(token)
        self.scraper.headers["Authorization"] = f"Bearer {self._token}"
        logger.info("Logged in to novelki.pl")

    def _api(
        self,
        path: str,
        params: Optional[Dict[str, Any]] = None,
        post: bool = False,
    ) -> Dict[str, Any]:
        if not self._token:
            raise LNException("novelki.pl requires login to use the API")
        url = f"{self.scraper.origin}api/{path}"
        if post:
            response = self.scraper.post(url, params=params)
        else:
            response = self.scraper.get(url, params=params)
        if response.status_code == 401:
            raise LNException("novelki.pl rejected the session token (HTTP 401)")
        try:
            body = response.json()
        except (ValueError, TypeError):
            raise LNException(
                f"novelki.pl returned non-JSON for {path} (HTTP {response.status_code})"
            )
        if not isinstance(body, dict) or body.get("status") != "success":
            meta = (body.get("_meta") or {}) if isinstance(body, dict) else {}
            raise LNException(
                f"novelki.pl {path} failed: {meta.get('message') or response.status_code}"
            )
        return body.get("data") or {}

    # -- helpers ------------------------------------------------------- #

    @staticmethod
    def _name_url(url: str) -> str:
        m = re.search(r"/project/([^/?#]+)", url or "")
        return m.group(1) if m else ""

    def _project_url(self, name_url: str) -> str:
        return f"{self.scraper.origin}project/{name_url}"

    def _search_result(self, project: Dict[str, Any]) -> SearchResult:
        return SearchResult(
            title=str(project.get("name") or project.get("full_name") or ""),
            url=self._project_url(str(project.get("name_url") or "")),
            info=str(project.get("author") or ""),
        )

    # -- search -------------------------------------------------------- #

    def search(self, query: str) -> Iterable[SearchResult]:
        data = self._api("projects", params={"text": query, "per_page": 24, "page": 1})
        return [self._search_result(p) for p in data.get("projects") or [] if p.get("name_url")]

    # -- novel info ---------------------------------------------------- #

    def read_novel(self, novel: Novel) -> None:
        novel.language = novel.language or self.language
        name_url = self._name_url(novel.url)
        if not name_url:
            raise LNException(f"Cannot determine project slug from {novel.url!r}")
        project = (self._api(f"project/{quote(name_url)}") or {}).get("project") or {}
        if not project:
            raise LNException(f"novelki.pl project {name_url!r} not found")

        novel.title = str(project.get("name") or name_url)
        novel.author = str(project.get("author") or "")
        novel.synopsis = str(project.get("description") or "")
        novel.status = {
            "Aktywny": NovelStatus.ongoing.value,
            "Zakończony": NovelStatus.completed.value,
            "Zawieszony": NovelStatus.hiatus.value,
        }.get(str(project.get("status") or ""), NovelStatus.unknown.value)
        tags = project.get("tags") or []
        if isinstance(tags, list):
            novel.tags = [str(t.get("name")) for t in tags if isinstance(t, dict) and t.get("name")]

        volume_list = sorted(
            project.get("volumes") or [],
            key=lambda v: float(v.get("number") or 0),
        )
        for vol in volume_list:
            vol_number = int(float(vol.get("number") or 0))
            novel.volumes.append(Volume(id=vol_number, title=f"Volume {vol_number}"))
            chap_list = sorted(
                vol.get("chapters") or [],
                key=lambda c: float(c.get("number") or 0),
            )
            for ch in chap_list:
                if not ch.get("url_code") or not ch.get("is_published"):
                    continue
                novel.add_chapter(
                    url=self._project_url(name_url) + f"/{ch['url_code']}",
                    title=str(ch.get("name") or f"Chapter {ch.get('number')}"),
                    volume=vol_number,
                )

    # -- chapter body -------------------------------------------------- #

    def download_chapter(self, chapter: Chapter) -> None:
        m = re.search(r"/project/([^/?#]+)/([^/?#]+)", chapter.url or "")
        if not m:
            raise LNException(f"Cannot parse chapter url {chapter.url!r}")
        name_url, url_code = m.group(1), m.group(2)
        data = self._api(f"project/{quote(name_url)}/{quote(url_code)}", post=True)
        content = ((data.get("chapter") or {}).get("content")) or ""
        if not str(content).strip():
            raise LNException(f"novelki.pl returned an empty body for {chapter.url}")
        chapter.body = str(content)
