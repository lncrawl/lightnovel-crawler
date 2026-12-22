"""itslovetranslation.blogspot.com: Blogger translation blog, built on BloggerLabelTemplate.

One novel is one label: ``Novel: <title>`` or ``NL Novel: <title>``. Other labels
(``Author: ...``, ``Summaries``) are not novels. The title is the label without its
prefix. Summary posts ("... Summary") that carry a novel label are not chapters.
"""

from __future__ import annotations

import re
from typing import Any

from bs4 import BeautifulSoup

from lncrawl.core.models import Chapter
from lncrawl.templates.blogger import BloggerLabelTemplate

_NOVEL_LABEL = re.compile(r"^(?:NL\s+)?Novel:\s*", re.IGNORECASE)


class ItsLoveTranslationCrawler(BloggerLabelTemplate):
    extended_features = True
    can_search = True
    base_url = ["https://itslovetranslation.blogspot.com/"]
    language = "en"
    skip_title_re = re.compile(
        r"^\s*(announcement|notice|index|table of contents)\b|\bsummary\s*$",
        re.IGNORECASE,
    )

    def initialize(self) -> None:
        super().initialize()
        # The part-link line between the parts of one chapter.
        self.cleaner.bad_text_regex.add(r"^\s*Continue to Part \d+\s*$")
        # "Proofreader/Editor: <name>" credit line under the title.
        self.cleaner.bad_text_regex.add(
            r"^\s*(?:Editor|Proofreader)(?:\s*/\s*(?:Editor|Proofreader))?\s*:\s*[^<>]{1,80}$"
        )

    def download_chapter(self, chapter: Chapter) -> None:
        super().download_chapter(chapter)
        chapter.body = self._strip_header(chapter.body or "")

    def _strip_header(self, body: str) -> str:
        """Drop the "<novel title> by <author>" block at the start of a chapter body."""
        title = getattr(self, "_novel_title", "")
        if not title:
            return body
        pattern = re.compile(rf"^{re.escape(title)}\s+by\s+\S", re.IGNORECASE)
        soup = BeautifulSoup(body or "", "html.parser")
        for tag in soup.find_all(recursive=False):
            text = " ".join(tag.get_text(" ").split())
            if not text:  # image-only block
                continue
            if pattern.match(text):
                tag.decompose()
                return str(soup)
            break
        return body

    def list_labels(self) -> list[Any]:
        return [t for t in super().list_labels() if _NOVEL_LABEL.match(t)]

    def label_title(self, label: str) -> str:
        return _NOVEL_LABEL.sub("", label).strip()
