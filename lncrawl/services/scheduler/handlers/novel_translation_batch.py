from ....context import ctx
from ....dao import Job
from ....enums import JobType
from ....exceptions import ServerErrors
from ._base import ItemBatchHandler


class NovelTranslationBatchHandler(ItemBatchHandler):
    batch_key = "novel_ids"
    child_key = "novel_id"
    gone = ServerErrors.no_such_novel

    @staticmethod
    def can_activate(job) -> bool:
        return (
            job.type == JobType.NOVEL_TRANSLATION_BATCH
            or job.type == JobType.FULL_NOVEL_TRANSLATION_BATCH
        )

    def create(self, item: str) -> Job:
        return ctx.jobs.translate_novel(
            self.user,
            item,
            self.require("language", "target language"),
            parent_id=self.job.id,
            full=self.job.type == JobType.FULL_NOVEL_TRANSLATION_BATCH,
        )
