from ....context import ctx
from ....dao import Job
from ....enums import JobType
from ....exceptions import ServerErrors
from ._base import ItemBatchHandler


class ChapterTranslationBatchHandler(ItemBatchHandler):
    batch_key = "chapter_ids"
    child_key = "chapter_id"
    gone = ServerErrors.no_such_chapter

    @staticmethod
    def can_activate(job) -> bool:
        return job.type == JobType.CHAPTER_TRANSLATION_BATCH

    def create_many(self, items: list[str]) -> list[Job]:
        language = self.require("language", "target language")
        return ctx.jobs.add_chapters(self.job, items, language)
