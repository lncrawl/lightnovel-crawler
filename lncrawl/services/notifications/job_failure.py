from ...enums import JobStatus
from ._job_report import JobReportMail


class JobFailureMail(JobReportMail):
    @staticmethod
    def can_activate(job) -> bool:
        return job.status == JobStatus.FAILED
