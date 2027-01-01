from sqlmodel import col, delete, insert as sa_insert, select

from ...context import ctx
from ...dao import NovelTag, Tag


class TagService:
    def __init__(self) -> None:
        pass

    def insert(self, names: list[str]) -> None:
        with ctx.db.session() as sess:
            existing = sess.exec(select(Tag.name).where(col(Tag.name).in_(names))).all()
            missing = set(names) - set(existing)
            if missing:
                sess.exec(sa_insert(Tag), params=[Tag(name=name).model_dump() for name in missing])
                sess.commit()

    def set_novel_tags(self, novel_id: str, tags: list[str]) -> None:
        """Update the tag vocabulary and replace a novel's tag associations."""
        cleaned = sorted({t.strip() for t in tags if t and t.strip()})
        self.insert(cleaned)
        with ctx.db.session() as sess:
            sess.exec(
                delete(NovelTag).where(
                    col(NovelTag.novel_id) == novel_id,
                )
            )
            if cleaned:
                sess.exec(
                    sa_insert(NovelTag),
                    params=[
                        NovelTag(
                            novel_id=novel_id,
                            tag_name=name,
                        ).model_dump()
                        for name in cleaned
                    ],
                )
            sess.commit()
