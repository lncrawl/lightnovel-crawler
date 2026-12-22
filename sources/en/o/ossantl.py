"""OssanTL (ossantl.my.id) — WordPress MangaStream translation group."""

from lncrawl.templates.mangastream import MangaStreamTLTemplate


class OssanTL(MangaStreamTLTemplate):
    has_mtl = False
    has_manga = False
    base_url = ["https://ossantl.my.id/"]
    language = "en"

    def initialize(self) -> None:
        super().initialize()
        self.cleaner.bad_tag_text_pairs.update(
            {
                "p": [
                    r"^\s*Thanks, and enjoy the chapter\s*$",
                    r"^\s*Translator (&|&amp;|and) Proofreader: OssanTL\s*$",
                    r"^\s*If you like my work, you can Support me on Ko-Fi or SociaBuzz\s*\.?\s*$",
                    r"^\s*Any amount will be appreciated\s*$",
                    r"^\s*You can support me by becoming a member\. Activate it directly on the Membership Status page.*$",
                ]
            }
        )
