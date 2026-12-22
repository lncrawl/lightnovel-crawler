"""racoochoco.com (RacooChoco) — English translations on the Fictioneer
WordPress theme.

Default Fictioneer layout ("``/story/<slug>/``", listing at ``/stories/``);
the WP REST API answers 401 to anonymous readers, so the template's HTML
route is used. The summary block carries labelled fields (Title, Translator,
Date Posted, Genres, Tags, Status, Description): the byline account is the
translator, not the original author, and genres/tags are kept separate as
the site distinguishes them. Tags such as "18+", "smut" or an
"explicit..." label (matched against the whole tag) mark a story adult.
Chapter groups on the story page become
volumes (the template's behaviour).
"""

from html import escape
import re
from typing import Dict, List, Optional

from lncrawl.core import Novel, PageSoup
from lncrawl.templates.fictioneer import FictioneerTemplate

_LABELS = {
    "translator",
    "author",
    "date posted",
    "genres",
    "tags",
    "status",
    "description",
}
# A label alone on a line ("Translator:") starts a section; an inline
# "Translator: X" carries its first value on the same line.
_LABEL_LINE_RE = re.compile(
    r"^(translator|author|date posted|genres|tags|status|description)"
    r"\s*:\s*(.*)$",
    re.IGNORECASE,
)
_ADULT_TAG_RE = re.compile(r"18\+|smut|explicit(?:\s.*)?", re.IGNORECASE)


class RacooChocoCrawler(FictioneerTemplate):
    base_url = ["https://racoochoco.com/"]
    language = "en"

    def _sections(self) -> Dict[str, List[str]]:
        raw = self.summary_html or ""
        if not raw:
            return {}
        lines = [
            x.strip()
            for x in self.scraper.make_soup(raw).get_text("\n", strip=True).split("\n")
            if x.strip()
        ]
        sections: Dict[str, List[str]] = {}
        current: Optional[str] = None
        for line in lines:
            match = _LABEL_LINE_RE.match(line)
            key = line.rstrip(":").strip().lower()
            if match and match.group(1).lower() in _LABELS:
                current = match.group(1).lower()
                sections.setdefault(str(current), [])
                if match.group(2).strip():
                    sections[str(current)].append(match.group(2).strip())
            elif key in _LABELS:
                current = key
                sections.setdefault(current, [])
            elif current is not None:
                sections[current].append(line)
        return sections

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        super().parse_summary(soup, novel)
        sections = self._sections()
        byline = [
            a.get_text(" ", strip=True)
            for a in soup.select(".story__identity-meta a.author")
            if a.get_text(" ", strip=True)
        ]
        template_author = novel.author or ""
        translators: List[str] = []
        for name in byline + sections.get("translator", []):
            if name and name not in translators:
                translators.append(name)
        novel.translators = translators
        author = sections.get("author", [])
        if author:
            novel.author = author[0]
        elif template_author and template_author not in byline:
            # An author the template found (e.g. a blurb "Author:" line)
            # stays; the byline account alone is the translator, not author.
            novel.author = template_author
        else:
            novel.author = ""

        blurb = sections.get("description", [])
        if blurb:
            novel.synopsis = "".join(f"<p>{escape(p)}</p>" for p in blurb)

    def parse_extra_metadata(self, soup: PageSoup, novel: Novel) -> None:
        super().parse_extra_metadata(soup, novel)
        sections = self._sections()
        genres = sections.get("genres", [])
        tags = sections.get("tags", [])
        all_tags = tags + genres + list(novel.tags) + list(novel.genres)
        if genres or tags:
            novel.genres = genres
            novel.tags = tags
        if any(_ADULT_TAG_RE.fullmatch(t.strip()) for t in all_tags):
            novel.is_adult = True
