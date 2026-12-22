"""thenightwithoutthedawn.blogspot.com (The Night Without the Dawn): English
translations of Chinese web novels, Blogger.

One label = one novel. The site has no novel pages, so the catalog is the label
list and each title is the common prefix of the novel's post titles. No
metadata is shown on the site, so none is set.
"""

from __future__ import annotations

from lncrawl.templates.blogger import BloggerLabelTemplate


class TheNightWithoutTheDawnCrawler(BloggerLabelTemplate):
    extended_features = True
    can_search = True
    base_url = ["https://thenightwithoutthedawn.blogspot.com/"]
    language = "en"
