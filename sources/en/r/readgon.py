"""READ GON (readgon.com) - Fictioneer theme.

The catalog is the site's ``fcn_story`` REST collection (one request, all
stories); the home page card list is empty on this theme. The story-card
parser is kept for search results. The byline on every story is the site's
uploader account, not an author, so it is cleared. Scheduled (future) chapter
rows are skipped by the template and counted in the log.
"""

from lncrawl.core import Chapter, Novel, PageSoup
from lncrawl.exceptions import LNException
from lncrawl.templates.fictioneer import FictioneerTemplate

_UPLOADER = {"readgon"}


class ReadGonCrawler(FictioneerTemplate):
    base_url = ["https://readgon.com/"]
    language = "en"
    rest_story_catalog = True

    def parse_extra_metadata(self, soup: PageSoup, novel: Novel) -> None:
        super().parse_extra_metadata(soup, novel)
        if (novel.author or "").strip().lower() in _UPLOADER:
            novel.author = ""
        # genres are the site's own pills in a section the template does not read
        genres = [
            a.get_text(" ", strip=True) for a in soup.select(".wn-story-genres .wn-genre-pill")
        ]
        novel.genres = list(dict.fromkeys([*novel.genres, *genres]))

    def download_chapter(self, chapter: Chapter) -> None:
        # the chapter page's HTML carries no prose on this site; the chapter
        # record in the REST API carries the full body
        slug = chapter.url.rstrip("/").rsplit("/", 1)[-1]
        origin = self.scraper.origin.rstrip("/")
        recs = self.scraper.get_json(
            f"{origin}/wp-json/wp/v2/fcn_chapter?slug={slug}&_fields=id,status,password,content"
        )
        if not recs:
            raise LNException(f"No chapter record for {chapter.url}")
        rec = recs[0]
        if rec.get("password"):
            raise LNException(f"Password-protected chapter: {chapter.url}")
        raw = (rec.get("content") or {}).get("rendered", "")
        body = self.scraper.make_soup(f"<div>{raw}</div>").select_one("div")
        text = body.get_text(" ", strip=True) if body else ""
        if not text or text.lower().startswith("loading chapter"):
            # the site once returned its loading placeholder in place of the text
            raise LNException(f"Empty or placeholder chapter body at {chapter.url}")
        chapter.body = self.cleaner.extract_contents(body)
