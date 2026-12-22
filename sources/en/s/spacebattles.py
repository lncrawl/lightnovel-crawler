"""SpaceBattles forum threads as novels (XenForo)."""

from lncrawl.templates.xenforo import XenForoTemplate


class SpaceBattlesCrawler(XenForoTemplate):
    base_url = "https://forums.spacebattles.com/"
    language = "en"
    cover_reject_words = ("favicon",)
    search_fallback_tags = True

    def initialize(self) -> None:
        super().initialize()
        self.scraper.headers["Accept-Language"] = "en-US,en;q=0.9"
