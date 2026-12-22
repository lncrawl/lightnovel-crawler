"""AlternateHistory.com forum threads as novels (XenForo)."""

from lncrawl.core import Novel, PageSoup
from lncrawl.templates.xenforo import XenForoTemplate


class AlternateHistoryCrawler(XenForoTemplate):
    base_url = "https://www.alternatehistory.com/forum/"
    language = "en"
    cover_reject_words = ()
    strip_expand_links = False

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        # The opening post serves as synopsis only when it is not chapter 1;
        # that check needs the chapter list, so it runs after parse_toc.
        pass

    def parse_toc(self, soup: PageSoup, novel: Novel) -> None:
        super().parse_toc(soup, novel)
        first = soup.select_one("article.message")
        if not first:
            return
        op_id = str(first.get("data-content") or "")[len("post-") :]
        opens_story = bool(op_id) and any(
            c.url.rstrip("/").endswith(f"/posts/{op_id}") for c in novel.chapters
        )
        body = first.select_one(".message-content .bbWrapper")
        if body and not opens_story:
            novel.synopsis = self.cleaner.extract_contents(body)[:4000]
