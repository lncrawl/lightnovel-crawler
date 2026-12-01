import json
import re
from typing import Any, Optional
from urllib.parse import SplitResult, urlsplit

from lncrawl.core import Novel, PageSoup, SoupTemplate


class SkyDemonOrder(SoupTemplate):
    base_url = "https://skydemonorder.com"
    novel_title_selector = "h1"
    chapter_body_selector = ".prose"

    def parse_cover(self, soup: PageSoup, novel: Novel) -> None:
        cover = soup.find("img", attrs={"alt": novel.title})
        if cover and cover.get("src"):
            novel.cover_url = self.absolute_url(cover["src"])
        else:
            super().parse_cover(soup, novel)

    def parse_authors(self, soup: PageSoup, novel: Novel) -> None:
        super().parse_authors(soup, novel)
        novel.author = novel.author or ""

    def parse_toc(self, soup: PageSoup, novel: Novel) -> None:
        project = urlsplit(self.scraper.last_url or novel.url)
        csrf_token = soup.select_one('meta[name="csrf-token"]').get("content")
        if not csrf_token:
            raise RuntimeError("No CSRF token found")

        livewire_script = soup.select_one('script[src*="livewire"]')
        livewire_path = re.search(r"(livewire-[a-f0-9]+)", livewire_script.get("src") or "")
        if not livewire_path:
            raise RuntimeError("Could not extract Livewire path")
        livewire_url = self.absolute_url(f"/{livewire_path.group(1)}/update")

        chapter_list = soup.find("div", attrs={"wire:name": "project.chapter-list"})
        snapshot = chapter_list.get("wire:snapshot")
        if not snapshot:
            raise RuntimeError("No Livewire chapter-list snapshot found")
        component = self._update_chapter_list(livewire_url, csrf_token, snapshot)

        chapter_soup = self.scraper.make_soup(component["effects"]["html"])
        chapters = self._legacy_chapters(chapter_soup, project)
        if chapters is None:
            chapters = self._free_chapters(livewire_url, csrf_token, component, project)

        for url, title in chapters:
            novel.add_chapter(url=url, title=title)

    def _update_chapter_list(
        self,
        url: str,
        token: str,
        snapshot: str,
        *,
        updates: Optional[dict[str, str]] = None,
        calls: Optional[list[dict[str, Any]]] = None,
    ) -> dict[str, Any]:
        # Livewire expects a JSON request body. A dict passed via data= is form-encoded.
        response = self.scraper.post(
            url,
            json={
                "components": [
                    {"snapshot": snapshot, "updates": updates or {}, "calls": calls or []}
                ]
            },
            headers={"X-CSRF-TOKEN": token, "X-Livewire": "", "Accept": "application/json"},
        )
        try:
            component = response.json()["components"][0]
            if not isinstance(component["effects"]["html"], str):
                raise ValueError("Expected HTML in Livewire effects")
        except (ValueError, KeyError, IndexError, TypeError) as error:
            content_type = response.headers.get("content-type", "unknown content type")
            raise RuntimeError(
                f"Sky Demon Order returned no Livewire chapter list "
                f"(HTTP {response.status_code}, {content_type})"
            ) from error
        return component

    def _legacy_chapters(
        self, soup: PageSoup, project: SplitResult
    ) -> Optional[list[tuple[str, str]]]:
        for element in soup.select("div[x-data]"):
            data = element["x-data"]
            free = re.search(r"freeChapters:\s*JSON\.parse\('(.+?)'\)", data)
            if not free:
                continue
            slug = re.search(r"projectSlug:\s*'([^']+)'", data)
            project_path = project.path.rstrip("/")
            if not slug or project_path != f"/projects/{slug.group(1)}":
                raise RuntimeError("Legacy chapter list does not match the project URL")
            raw_json = re.sub(
                r"\\u([0-9a-fA-F]{4})",
                lambda match: chr(int(match.group(1), 16)),
                free.group(1),
            ).replace("\\'", "'")
            chapters: list[tuple[str, str]] = []
            for item in reversed(json.loads(raw_json)):
                url = self._chapter_url(f"{project_path}/{item['slug']}", project)
                if url:
                    chapters.append((url, item["title"]))
            return chapters
        return None

    def _free_chapters(
        self, url: str, token: str, component: dict[str, Any], project: SplitResult
    ) -> list[tuple[str, str]]:
        component = self._update_chapter_list(
            url, token, component["snapshot"], updates={"filter": "free", "sort": "oldest"}
        )
        chapters: dict[str, str] = {}
        page = 1

        while True:
            state = json.loads(component["snapshot"])["data"]
            if state.get("filter") != "free" or state.get("sort") != "oldest":
                raise RuntimeError("Livewire did not select free chapters in ascending order")

            soup = self.scraper.make_soup(component["effects"]["html"])
            previous_count = len(chapters)
            for row in soup.select('a[data-test="chapter-row"][href]'):
                chapter_url = self._chapter_url(row["href"], project)
                if chapter_url:
                    title = row.select_one("span.truncate") or row.select_one(
                        '[data-test="chapter-number"]'
                    )
                    chapters.setdefault(
                        chapter_url, title.text.strip() or chapter_url.rsplit("/", 1)[-1]
                    )

            next_button = soup.find("button", attrs={"wire:click": "nextPage"})
            if not next_button:
                next_button = soup.select_one('button[aria-label="Next page"]')
            has_next = bool(next_button) and not next_button.has_attr("disabled")
            if len(chapters) == previous_count and (page > 1 or has_next):
                raise RuntimeError(f"Sky Demon Order pagination did not advance at page {page}")
            if not has_next:
                return list(chapters.items())
            if next_button.get("wire:click") != "nextPage":
                raise RuntimeError("Sky Demon Order changed the next-page action")

            component = self._update_chapter_list(
                url,
                token,
                component["snapshot"],
                calls=[{"path": "", "method": "nextPage", "params": []}],
            )
            page += 1

    def _chapter_url(self, href: str, project: SplitResult) -> Optional[str]:
        url = self.absolute_url(href, page_url=project.geturl())
        target = urlsplit(url)
        prefix = project.path.rstrip("/") + "/"
        chapter_slug = target.path.removeprefix(prefix)
        if (
            target.netloc == project.netloc
            and target.path.startswith(prefix)
            and chapter_slug not in ("", ".", "..")
            and "/" not in chapter_slug
            and not target.query
            and not target.fragment
        ):
            return url
        return None
