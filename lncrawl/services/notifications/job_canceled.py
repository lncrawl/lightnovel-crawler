from ...enums import JobStatus
from ._job_report import JobReportMail


class JobCanceledMail(JobReportMail):
    @staticmethod
    def can_activate(job) -> bool:
        return job.status == JobStatus.CANCELED
