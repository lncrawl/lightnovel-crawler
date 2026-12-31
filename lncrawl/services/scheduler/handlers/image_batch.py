from ....context import ctx
from ....dao import Job
from ....enums import JobType
from ._base import ItemBatchHandler


class ImageBatchHandler(ItemBatchHandler):
    batch_key = "image_ids"
    child_key = "image_id"

    @staticmethod
    def can_activate(job) -> bool:
        return job.type == JobType.IMAGE_BATCH

    def create(self, item: str) -> Job:
        return ctx.jobs.fetch_image(
            self.user,
            item,
            parent_id=self.job.id,
            novel_id=self.job.extra.get("novel_id"),
            novel_title=self.job.extra.get("novel_title"),
            chapter_id=self.job.extra.get("chapter_id"),
            chapter_title=self.job.extra.get("chapter_title"),
        )
