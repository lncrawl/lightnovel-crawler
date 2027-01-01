import builtins

import sqlmodel as sq

from ...context import ctx
from ...dao import Chapter, ChapterImage
from ...exceptions import ServerErrors
from ...utils.file_tools import link_or_copy


class ChapterImageService:
    def __init__(self) -> None:
        pass

    def list(
        self,
        novel_id: str | None = None,
        volume_id: str | None = None,
        chapter_id: str | None = None,
        is_crawled: bool | None = None,
    ) -> list[ChapterImage]:
        with ctx.db.session() as sess:
            stmt = sq.select(ChapterImage)
            if novel_id:
                stmt = stmt.where(ChapterImage.novel_id == novel_id)
            if volume_id:
                chapters = sq.select(Chapter.id).where(Chapter.volume_id == volume_id)
                stmt = stmt.where(sq.col(ChapterImage.chapter_id).in_(chapters))
            if chapter_id:
                stmt = stmt.where(ChapterImage.chapter_id == chapter_id)
            if is_crawled:
                stmt = stmt.where(sq.col(ChapterImage.is_done).is_(True))
            items = sess.exec(stmt).all()
            return list(items)

    def list_ids(
        self,
        novel_id: str | None = None,
        chapter_id: str | None = None,
    ) -> builtins.list[str]:
        with ctx.db.session() as sess:
            stmt = sq.select(ChapterImage.id)
            if novel_id:
                stmt = stmt.where(ChapterImage.novel_id == novel_id)
            if chapter_id:
                stmt = stmt.where(ChapterImage.chapter_id == chapter_id)
            items = sess.exec(stmt).all()
            return list(items)

    def get(self, image_id: str) -> ChapterImage:
        with ctx.db.session() as sess:
            image = sess.get(ChapterImage, image_id)
            if not image:
                raise ServerErrors.no_such_file
            return image

    def get_many(self, image_ids: builtins.list[str]) -> builtins.list[ChapterImage]:
        with ctx.db.session() as sess:
            stmt = sq.select(ChapterImage).where(sq.col(ChapterImage.id).in_(image_ids))
            items = sess.exec(stmt).all()
            return list(items)

    def keep_ids(
        self,
        chapter: Chapter,
        body: str,
        images: dict[str, str],
    ) -> tuple[str, dict[str, str]]:
        """The text and the pictures of a chapter, with the ids that its pictures have already.

        Until 4.18 an id was made in another way. The translations of the chapter name the old ones,
        and a text that did not change is not translated again.
        """
        known = {image.url: image.id for image in self.list(chapter_id=chapter.id)}
        kept: dict[str, str] = {}
        for id, url in images.items():
            kept_id = known.get(url, id)
            body = body.replace(id, kept_id)
            kept[kept_id] = url
        return body, kept

    def sync(self, chapter: Chapter, images: dict[str, str]):
        with ctx.db.session() as sess:
            existing = {
                img.id: img
                for img in sess.exec(
                    sq.select(ChapterImage).where(ChapterImage.chapter_id == chapter.id)
                ).all()
            }

            wk = set(images.keys())
            ek = set(existing.keys())
            to_insert = wk - ek
            to_delete = ek - wk

            if to_insert:
                crawler_version = chapter.extra.get("crawler_version")
                sess.exec(
                    sq.insert(ChapterImage),
                    params=[
                        ChapterImage(
                            id=id,
                            url=images[id],
                            chapter_id=chapter.id,
                            novel_id=chapter.novel_id,
                            extra={"crawler_version": crawler_version},
                        ).model_dump()
                        for id in to_insert
                    ],
                )
                sess.commit()
                # Before the old ones go: one of them can be the same picture under another id
                self.reuse(*(x for x in self.list(chapter_id=chapter.id) if x.id in wk))

            if to_delete:
                sess.exec(sq.delete(ChapterImage).where(sq.col(ChapterImage.id).in_(to_delete)))
                for id in to_delete:
                    file = existing[id].image_file
                    ctx.files.resolve(file).unlink(True)
                sess.commit()

    def reuse(self, *images: ChapterImage) -> None:
        """Give each of *images*, all of one novel, the file of the same picture in another chapter.

        Some sites put one picture in every chapter, and a novel can have thousands. Each chapter
        keeps a row and a file name of its own, so it can be refreshed or deleted alone, but the
        names lead to a single file that was downloaded once.
        """
        missing = {image.url: image for image in images if not image.is_available}
        if not missing:
            return

        novel_id = images[0].novel_id
        with ctx.db.session() as sess:
            # The latest first, since the files of older ones may have been deleted to free space.
            # Only two columns, because the same picture can have a row for every chapter.
            known = sess.exec(
                sq.select(ChapterImage.id, ChapterImage.url)
                .where(
                    ChapterImage.novel_id == novel_id,
                    sq.col(ChapterImage.url).in_(missing.keys()),
                    sq.col(ChapterImage.is_done).is_(True),
                )
                .order_by(sq.col(ChapterImage.updated_at).desc())
            ).all()

            for known_id, url in known:
                source = ctx.files.resolve(ChapterImage.file_of(novel_id, known_id))
                if url not in missing or not source.is_file():
                    continue
                image = missing.pop(url)
                link_or_copy(source, ctx.files.resolve(image.image_file))
                image.is_done = True
                sess.merge(image)
            sess.commit()
