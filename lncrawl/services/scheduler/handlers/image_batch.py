from ....context import ctx
from ....dao import Job
from ....enums import JobType
from ....exceptions import ServerErrors
from ._base import ItemBatchHandler


class ImageBatchHandler(ItemBatchHandler):
    batch_key = "image_ids"
    child_key = "image_id"
    gone = ServerErrors.no_such_file

    @staticmethod
    def can_activate(job) -> bool:
        return job.type == JobType.IMAGE_BATCH

    def create_many(self, items: list[str]) -> list[Job]:
        return ctx.jobs.add_images(self.job, items)
