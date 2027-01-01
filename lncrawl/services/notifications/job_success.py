from ...enums import JobStatus
from ._job_report import JobReportMail


class JobSuccessMail(JobReportMail):
    @staticmethod
    def can_activate(job) -> bool:
        return job.status == JobStatus.SUCCESS
