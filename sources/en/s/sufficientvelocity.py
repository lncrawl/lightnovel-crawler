"""Sufficient Velocity forum threads as novels (XenForo)."""

from lncrawl.templates.xenforo import XenForoTemplate


class SufficientVelocityCrawler(XenForoTemplate):
    base_url = "https://forums.sufficientvelocity.com/"
    language = "en"
    cover_reject_words = ("logo_icon",)

    def initialize(self) -> None:
        super().initialize()
        self.scraper.headers["Accept-Language"] = "en-US,en;q=0.9"
