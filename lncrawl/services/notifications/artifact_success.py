from ...enums import JobStatus, JobType
from ._novel_report import NovelReportMail


class ArtifactSuccessMail(NovelReportMail):
    @staticmethod
    def can_activate(job) -> bool:
        if job.status != JobStatus.SUCCESS:
            return False
        return job.type in (JobType.ARTIFACT, JobType.ARTIFACT_BATCH)
