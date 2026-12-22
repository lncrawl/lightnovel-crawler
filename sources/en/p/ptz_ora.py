"""Petalzee Ora / PTZ Ora (ptz-ora.com) — English translations on Fictioneer.

Stock Fictioneer markup: stories at ``/story/<slug>/``, catalogue at
``/stories/`` (73 stories), chapters at ``/chapter/<slug>/`` in one
``all_chapters`` group (the template follows the row links as given).
The two sampled novels (126 and 74 chapters) are all ``_publish`` rows
— no ``_premium``, ``_password`` or lock icon — despite a home heading
"Latest Premium Chapters" and a Top Up menu. The template still skips
and logs any restricted row wherever it appears, and premium links are
never fetched.

The site distinguishes genres from tags: genre pills
(``.story__taxonomies a._taxonomy-genre``) go to ``genres`` and tag
pills (``.story__tags-and-warnings a._taxonomy-post_tag``) to ``tags``.
Status words shown as pills (e.g. "Completed") are the novel status,
not a genre or tag, and are filtered out. The ``a.author`` byline is
the WordPress posting account (uploader/translator — different
accounts on different stories), not the original author, so it goes
to ``translators`` and ``novel_author`` stays empty unless the blurb
carries an ``Author:`` line.
"""

from typing import Iterable, List

from lncrawl.core import Novel, PageSoup
from lncrawl.templates.fictioneer import _STATUS, FictioneerTemplate


def _pills(pills: Iterable[PageSoup]) -> List[str]:
    out: List[str] = []
    for pill in pills:
        if "_fandom" in str(pill.get("class") or "").split():
            continue
        text = pill.get_text(" ", strip=True)
        if text and text.lower() not in _STATUS and text not in out:
            out.append(text)
    return out


class PtzOraCrawler(FictioneerTemplate):
    base_url = ["https://ptz-ora.com/"]
    language = "en"

    def parse_translators(self, soup: PageSoup, novel: Novel) -> None:
        # the template took the WP posting account as the author; it is
        # the uploader/translator, not the original author
        byline = list(
            dict.fromkeys(
                a.get_text(" ", strip=True)
                for a in soup.select(".story__identity-meta a.author")
                if a.get_text(" ", strip=True)
            )
        )
        novel.translators = byline
        parts = [p.strip() for p in (novel.author or "").split(",") if p.strip()]
        if parts and all(p in byline for p in parts):
            # author came only from the byline; a blurb ``Author:`` line stays
            novel.author = ""

    def parse_extra_metadata(self, soup: PageSoup, novel: Novel) -> None:
        super().parse_extra_metadata(soup, novel)
        novel.genres = _pills(soup.select(".story__taxonomies a._taxonomy-genre"))
        novel.tags = _pills(soup.select(".story__tags-and-warnings a._taxonomy-post_tag"))
