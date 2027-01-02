from markupsafe import Markup

from ...assets import emails
from ...context import ctx
from ...dao import Job, User
from ...utils.file_tools import format_size
from ._base import MailNotification


class NovelReportMail(MailNotification):
    """Describes the novel of a request, with links to the files that it made."""

    def send(self, user: User, job: Job) -> None:
        novel_id = job.extra.get("novel_id")
        if not novel_id:
            return

        novel = ctx.novels.get(novel_id)
        if job.extra.get("volume_serials"):
            latest = ctx.artifacts.list_made_by(job.id)
        else:
            latest = ctx.artifacts.list_latest(
                novel.id,
                language=job.extra.get("language"),
                volume=job.extra.get("volume"),
            )

        base_url = ctx.config.server.base_url
        job_url = f"{base_url}/job/{job.id}"
        novel_title = novel.title or "Unknown"
        novel_authors = novel.authors or "Unknown"
        chapter_count = novel.chapter_count or "?"
        volume_count = novel.volume_count or "?"
        # A synopsis is markup. Only its text goes into the mail, cut after the tags are gone.
        novel_synopsis = Markup(novel.synopsis or "").striptags()

        token = ctx.users.generate_mail_token(user)
        artifacts = [
            {
                "format": str(item.format),
                "size": format_size(item.file_size or 0),
                "name": ctx.files.resolve(item.output_file).name,
                "url": f"{base_url}/static/{item.output_file}?token={token}",
            }
            for item in latest
            if item.updated_at >= job.created_at
        ]

        if len(novel_synopsis) > 300:
            novel_synopsis = f"{novel_synopsis[:300]}..."

        body = emails.job_full_novel_template().render(
            job_url=job_url,
            artifacts=artifacts,
            novel_title=novel_title,
            novel_authors=novel_authors,
            chapter_count=chapter_count,
            volume_count=volume_count,
            novel_synopsis=novel_synopsis,
        )

        ctx.mail.send(user.email, novel_title, body)
