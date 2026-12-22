"""Blume Verse (blume-verse.com) — WordPress MangaStream translation site."""

from lncrawl.templates.mangastream import MangaStreamTLTemplate


class BlumeVerseCrawler(MangaStreamTLTemplate):
    has_mtl = False
    has_manga = False
    base_url = ["https://blume-verse.com/"]
    language = "en"
