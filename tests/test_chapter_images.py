"""The pictures of a chapter that is downloaded again."""

from hashlib import sha256
from types import SimpleNamespace

from helpers import add_novel, add_user, chapter_of

from lncrawl.context import ctx
from lncrawl.dao import ChapterImage, ChapterTranslation
from lncrawl.services.crawling.crawler import picture_id

PICTURE = "https://example.com/picture.jpg"


class Site:
    """Reads a chapter of a line and a picture."""

    version, tier = 2, "spec"

    def __init__(self) -> None:
        self.scraper = SimpleNamespace(signal=None)

    def download_chapter(self, chapter) -> None:
        chapter.body, chapter.success = "<p>Text</p>", True

    def format_chapter(self, chapter, chapter_id: str) -> None:
        id = picture_id(chapter_id, PICTURE)
        chapter.body += text_with(id)
        chapter.images[id] = PICTURE


def text_with(id: str) -> str:
    return f'<p><img src="images/{id}.jpg" alt="{id}"></p>'


def test_a_translation_keeps_its_pictures_when_the_chapter_is_downloaded_again():
    user, novel = add_user(), add_novel(chapters=1)
    chapter = ctx.chapters.get(chapter_of(novel))
    old = "0" * 32  # until 4.18 it was made of the address of the chapter
    body = f"<p>Text</p>{text_with(old)}"
    image = ChapterImage(
        id=old,
        novel_id=novel.id,
        chapter_id=chapter.id,
        url=PICTURE,
        is_done=True,
    )
    translation = ChapterTranslation(
        novel_id=novel.id,
        chapter_serial=chapter.serial,
        language="fr",
        chapter_title="Un",
        content_hash=sha256(body.encode()).hexdigest(),
    )
    with ctx.db.session() as sess:
        sess.add_all([image, translation])
        sess.commit()
    ctx.files.save_text(chapter.content_file, body)
    ctx.files.save_text(translation.content_file, f"<p>Texte</p>{text_with(old)}")
    file = ctx.files.resolve(image.image_file)
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_bytes(b"picture")

    fetch_chapter = type(ctx.crawler).fetch_chapter  # `sites` puts another one in its place
    fetch_chapter(ctx.crawler, user.id, chapter.id, custom=Site(), refresh=True)

    assert ctx.images.list_ids(chapter_id=chapter.id) == [old]
    assert file.read_bytes() == b"picture"
    # With the same text, the translation is not made again
    text = ctx.files.load_text(chapter.content_file)
    assert sha256(text.encode()).hexdigest() == translation.content_hash
