from ....context import ctx
from ....dao import Job
from ....enums import JobType
from ._base import ItemBatchHandler


class ChapterBatchHandler(ItemBatchHandler):
    batch_key = "chapter_ids"
    child_key = "chapter_id"

    @staticmethod
    def can_activate(job) -> bool:
        return job.type == JobType.CHAPTER_BATCH

    def create(self, item: str) -> Job:
        return ctx.jobs.fetch_chapter(
            self.user,
            item,
            parent_id=self.job.id,
            novel_title=self.job.extra.get("novel_title"),
        )
