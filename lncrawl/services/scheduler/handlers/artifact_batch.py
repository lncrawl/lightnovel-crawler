from collections.abc import Iterable

from ....context import ctx
from ....dao import Job
from ....enums import JobType, OutputFormat
from ....exceptions import ServerErrors
from ._base import ItemBatchHandler


class ArtifactBatchHandler(ItemBatchHandler):
    batch_key = "formats"
    child_key = "format"
    gone = ServerErrors.no_such_novel

    @staticmethod
    def can_activate(job) -> bool:
        return job.type == JobType.ARTIFACT_BATCH

    def items(self) -> Iterable[tuple[int | None, OutputFormat]]:
        """Each volume with the formats as they were asked for, after the EPUB if one is
        converted from it. The volume is None for the whole novel."""
        formats = list(map(OutputFormat, super().items()))
        if ctx.binder.depends_on_epub.intersection(formats):
            formats.insert(0, OutputFormat.epub)
        volumes = self.job.extra.get("volume_serials") or [self.job.extra.get("volume")]
        return [(volume, format) for volume in volumes for format in dict.fromkeys(formats)]

    def item_of(self, child: Job) -> tuple[int | None, OutputFormat]:
        return child.extra.get("volume"), OutputFormat(child.extra["format"])

    def create(self, item: tuple[int | None, OutputFormat]) -> Job:
        volume, format = item
        epub_job_id = None
        if format in ctx.binder.depends_on_epub:
            epub_job_id = next(
                job.id for job in self.children if self.item_of(job) == (volume, OutputFormat.epub)
            )
        return ctx.jobs.make_artifact(
            self.user,
            self.require("novel_id"),
            format,
            parent_id=self.job.id,
            depends_on=epub_job_id,
            language=self.job.extra.get("language"),
            volume=volume,
            novel_title=self.job.extra.get("novel_title"),
        )
