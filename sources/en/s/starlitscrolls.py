"""starlitscrolls.com (Starlit Scrolls) — English translations, Blogger.

One label = one novel ("AEM - Chapter N"). Catalog, novel page, early-access
(Ko-fi) skipping and chapter bodies are shared in
``lncrawl.templates.blogger.BloggerKofiTemplate``. The site shows no author,
translator or tags, so none are set.
"""

from __future__ import annotations

from lncrawl.templates.blogger import BloggerKofiTemplate


class StarlitScrollsCrawler(BloggerKofiTemplate):
    extended_features = True
    can_search = True
    base_url = ["https://www.starlitscrolls.com/"]
    language = "en"
