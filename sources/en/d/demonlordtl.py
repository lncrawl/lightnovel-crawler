"""Demon Lord Translations (demonlordtl.com) — WordPress MangaStream site."""

from lncrawl.templates.mangastream import MangaStreamTLTemplate


class DemonLordTL(MangaStreamTLTemplate):
    has_mtl = False
    has_manga = False
    base_url = ["https://demonlordtl.com/"]
    language = "en"
