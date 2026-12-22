"""sutekisteaktranslations.com: WordPress + Jetpack/Elementor. One category =
one novel, posts = chapters (WP REST). Lock state measured on 12 of 82
novels (~2,600 chapters listed, 60 bodies sampled): no protected posts, no
lock markup. Novel cover from the series page (/series/<slug>/)."""

import re
from typing import Any, Dict
from urllib.parse import urlparse

from lncrawl.core import Novel, PageSoup
from lncrawl.templates.wpcategory import WpCategoryTemplate


class SutekiSTeaKCrawler(WpCategoryTemplate):
    base_url = [
        "https://sutekisteaktranslations.com/",
        "https://www.sutekisteaktranslations.com/",
    ]
    language = "en"

    category_search = True
    skip_locked_posts = True
    body_from_rest = True

    def initialize(self) -> None:
        super().initialize()
        # Jetpack series box ("This entry is part N of N in the series ...")
        self.cleaner.bad_css.add(".pps-series-post-details")

    def parse_novel_extras(self, cat: Dict[str, Any], soup: PageSoup, novel: Novel) -> None:
        slug = urlparse(cat["link"]).path.rstrip("/").split("/")[-1]
        page = self.scraper.get_soup(f"{self.home_url}series/{slug}/")
        for img in page.find_all("img"):
            src = self.image_url(img) or ""
            if "/wp-content/uploads/" in src and not re.search(r"giphy|logo", src, re.IGNORECASE):
                novel.cover_url = src
                break
