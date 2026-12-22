"""whimsicalreads.com (Whimsical Reads) — Madara translation-group site, many 18+."""

import re

from lncrawl.core import Novel, NovelStatus, PageSoup
from lncrawl.templates.madara import MadaraTLTemplate

_STATUS_LABEL = re.compile(
    r"^(completed|complete|ongoing|on going|hiatus|updating|dropped|cancell?ed)$",
    re.IGNORECASE,
)
_TYPE_LABEL = re.compile(
    r"^(web ?novels?|light novels?|novels?)(\s+(cn|kr|jp|en|chinese|korean|japanese))?$",
    re.IGNORECASE,
)
_TL_PREFIX = re.compile(r"^(?:tl|translator)\s*:\s*(.+)$", re.IGNORECASE)


def _keep(label: str) -> bool:
    return not _STATUS_LABEL.match(label) and not _TYPE_LABEL.match(label)


class WhimsicalReadsCrawler(MadaraTLTemplate):
    base_url = ["https://whimsicalreads.com/"]
    language = "en"

    def initialize(self) -> None:
        super().initialize()
        self.cleaner.bad_css.update([".chapter-warning"])

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        tag = soup.select_one(
            ".description-summary .summary__content, .description-summary, .manga-excerpt"
        )
        if tag and not any(p.get_text(strip=True) for p in tag.find_all("p")):
            for meta in soup.select(
                'meta[property="og:description"], meta[name="description"], '
                'meta[property="twitter:description"], '
                'meta[name="twitter:description"]'
            ):
                meta.decompose()
            novel.synopsis = ""
            return
        super().parse_summary(soup, novel)

    def parse_translators(self, soup: PageSoup, novel: Novel) -> None:
        super().parse_translators(soup, novel)
        artists = self._field_values(self._content_items(soup), "artist")
        translators = []
        for name in artists:
            match = _TL_PREFIX.match(name)
            if match and match.group(1).strip():
                translators.append(match.group(1).strip())
        if translators:
            novel.translators = translators

    def parse_extra_metadata(self, soup: PageSoup, novel: Novel) -> None:
        super().parse_extra_metadata(soup, novel)
        types = self._field_values(self._content_items(soup), "type")
        if types:
            novel.edition = types[0]
        if soup.select_one(".manga-title-badges.fin") or any(
            v.lower() == "completed"
            for v in self._field_values(self._content_items(soup), "release")
        ):
            novel.status = NovelStatus.completed.value
        novel.genres = [t for t in novel.genres if _keep(t)]
        novel.tags = [t for t in novel.tags if _keep(t)]

    def is_locked_row(self, li: PageSoup, marks_free: bool) -> bool:
        classes = li.get("class").lower()
        if (
            "premium-block" in classes
            or "premium" in classes.split()
            or li.select_one(".fa-lock, .icon-lock")
        ):
            return True
        a = li.select_one("a")
        href = a.get("href").strip() if a else ""
        anchor_classes = a.get("class").lower() if a else ""
        if (
            not href
            or href.startswith("#")
            or href.lower().startswith("javascript:")
            or "coin" in classes
            or "coin" in anchor_classes
        ):
            return True
        return super().is_locked_row(li, marks_free)
