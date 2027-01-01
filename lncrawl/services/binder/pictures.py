"""The pictures of a book, each of them once however many chapters show it."""

import re

from ...context import ctx
from ...dao import Artifact, ChapterImage, Volume

_REFERENCE = re.compile(r"\bimages/([\w\-]+)\.jpg")
_PICTURE = re.compile(r'<img\b[^>]*\bsrc="images/([\w\-]+)\.jpg"[^>]*>')
_PARAGRAPH = re.compile(rf"<p\b[^>]*>\s*{_PICTURE.pattern}\s*</p>")


class BookPictures:
    def __init__(self, artifact: Artifact, volume: Volume | None) -> None:
        found = ctx.images.list(
            novel_id=artifact.novel_id,
            volume_id=volume.id if volume else None,
        )
        by_url: dict[str, ChapterImage] = {}
        for image in found:
            if image.url not in by_url and image.is_available:
                by_url[image.url] = image

        self.images = list(by_url.values())
        self._kept = {image.id: by_url[image.url].id for image in found if image.url in by_url}

    def point(self, text: str) -> str:
        """Lead every picture in the text of a chapter to the one that the book holds.

        One that was not downloaded is left out, with the paragraph that held nothing else.
        """
        for pattern in (_PARAGRAPH, _PICTURE):
            text = pattern.sub(lambda m: m[0] if m[1] in self._kept else "", text)
        return _REFERENCE.sub(lambda m: f"images/{self._kept.get(m[1], m[1])}.jpg", text)
