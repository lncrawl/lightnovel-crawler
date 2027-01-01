from __future__ import annotations

from collections.abc import Callable
import contextlib
from email.mime.text import MIMEText
from functools import cached_property
import logging
from smtplib import SMTP, SMTPServerDisconnected
from threading import Event, Thread
import time

from imap_tools import AND, MailBox, MailBoxUnencrypted, MailMessage, MailMessageFlags
import lxml.etree
import lxml.html
from markupsafe import Markup

from ...assets import emails
from ...context import ctx
from ...dao import Job, JobStatus, User
from ...exceptions import ServerError, ServerErrors
from ...utils.event_lock import EventLock
from ...utils.file_tools import format_size

logger = logging.getLogger(__name__)

_IMAP_BACKOFF_BASE = 5
_IMAP_BACKOFF_MAX = 300
_IMAP_MAX_RETRIES = 10
_IMAP_SCAN_INTERVAL = 30


def _reply_subject(received: str | None, default: str) -> str:
    """The subject of an answer to a mail with subject *received*, or *default* when it is ours."""
    subject = (received or "").strip()
    if not subject:
        return default
    return subject if subject.lower().startswith("re:") else f"Re: {subject}"


def _is_automatic(msg: MailMessage) -> bool:
    """Whether a program sent the mail, such as an out-of-office note or a bounce."""
    auto = (msg.obj.get("Auto-Submitted") or "").strip().lower()
    if auto and auto != "no":
        return True
    precedence = (msg.obj.get("Precedence") or "").strip().lower()
    return precedence in ("bulk", "junk", "list", "auto_reply")


def _header_safe(value: str, *, max_length: int = 998) -> str:
    """Strip CR/LF and other control characters from a header value.

    Reply threading reuses the incoming Subject / Message-ID verbatim; an RFC2047
    encoded-word can decode to bytes with embedded newlines, which makes
    `msg.as_string()` raise and (since the message is only flagged on success) wedges
    the invite handler into an endless reprocess loop. Sanitizing keeps assembly safe.
    """
    cleaned = "".join(c for c in value if c == "\t" or (c >= " " and c != "\x7f"))
    return cleaned.strip()[:max_length]


class MailService:
    def __init__(self) -> None:
        self._imap_lock: Event
        self._imap_listener: Thread
        self._smtp_lock = EventLock()

    @property
    def sender(self) -> str:
        return ctx.config.mail.smtp_sender or ctx.config.mail.smtp_username

    def start(self):
        self._smtp_lock = EventLock()  # `close` ends the one before for good
        if ctx.config.mail.imap_enabled:
            logger.info("Starting Mailbox listener...")
            self._imap_lock = Event()
            self._imap_listener = Thread(
                target=self._run_imap,
                args=[self._imap_lock],
                daemon=True,
            )
            self._imap_listener.start()

    def close(self):
        self._smtp_lock.abort()
        if hasattr(self, "_imap_lock"):
            self._imap_lock.set()
        self._drop_connection()
        if hasattr(self, "_imap_listener"):
            self._imap_listener.join(timeout=5)

    def ensure_enabled(self) -> None:
        """For a mail that somebody waits for, as `send` leaves it out without a word."""
        if not ctx.config.mail.smtp_enabled:
            raise ServerErrors.mail_not_set_up

    @cached_property
    def server(self) -> SMTP:
        if not ctx.config.mail.smtp_enabled:
            raise ServerErrors.smtp_server_unavailable.with_extra("disabled")

        smtp_server = ctx.config.mail.smtp_server
        smtp_port = ctx.config.mail.smtp_port
        smtp_user = ctx.config.mail.smtp_username
        smtp_pass = ctx.config.mail.smtp_password
        if not all([smtp_server, smtp_port, smtp_user, smtp_pass]):
            raise ServerErrors.smtp_server_unavailable.with_extra("missing config")

        logger.info("Preparing mail server...")
        server = SMTP(smtp_server, smtp_port, timeout=30)
        try:
            if ctx.config.mail.smtp_starttls:
                server.starttls()
            server.login(smtp_user, smtp_pass)
            logger.info(f"Connected with SMTP server: {smtp_server}")
            return server
        except Exception as e:
            server.close()
            raise ServerErrors.smtp_server_login_fail from e

    def _drop_connection(self) -> None:
        server = self.__dict__.pop("server", None)
        if server is not None:
            with contextlib.suppress(Exception):
                server.close()

    def _ensure_connection(self) -> SMTP:
        # SMTP servers drop idle connections; probe the cached one and
        # reconnect if it went stale
        server = self.server
        try:
            status, _ = server.noop()
        except Exception:
            status = -1
        if status != 250:
            logger.info("SMTP connection lost, reconnecting...")
            self._drop_connection()
            server = self.server
        return server

    def send(
        self,
        email: str,
        subject: str,
        html_body: str,
        *,
        in_reply_to: str | None = None,
        references: str | None = None,
    ):
        if not ctx.config.mail.smtp_enabled:
            logger.debug(f"SMTP disabled, skipping email to {email!r}")
            return

        # Minify HTML
        tree = lxml.html.fromstring(html_body)
        minified = lxml.etree.tostring(tree, encoding="unicode", pretty_print=False)

        # Create mail body
        msg = MIMEText(minified, "html")
        msg["Subject"] = _header_safe(subject, max_length=200)
        msg["From"] = self.sender
        msg["To"] = email

        in_reply_to = _header_safe(in_reply_to) if in_reply_to else None
        references = _header_safe(references) if references else None
        if in_reply_to:
            msg["In-Reply-To"] = in_reply_to
            chain = f"{references} {in_reply_to}".strip() if references else in_reply_to
            msg["References"] = chain

        try:
            with self._smtp_lock:
                server = self._ensure_connection()
                try:
                    server.sendmail(msg["From"], [msg["To"]], msg.as_string())
                except SMTPServerDisconnected:
                    self._drop_connection()
                    self.server.sendmail(msg["From"], [msg["To"]], msg.as_string())
        except ServerError:
            raise
        except Exception as e:
            raise ServerErrors.email_send_failure from e

    def in_background(self, send: Callable[[], None]) -> None:
        """Run *send* on a thread of its own, and only log what goes wrong.

        For a mail that anybody can ask for: the request is answered at once, so that
        neither its time nor an error tells whether there was a mail to send.
        """

        def run() -> None:
            try:
                send()
            except Exception as e:
                logger.error(f"Failed to send an email. {e!r}", exc_info=ctx.logger.is_debug)

        Thread(target=run, name="mail", daemon=True).start()

    def send_invite(
        self,
        email: str,
        inviter_name: str,
        link: str,
        *,
        token: str = "",
        signup_url: str = "",
        reply_subject: str | None = None,
        in_reply_to: str | None = None,
        references: str | None = None,
    ):
        subject = _reply_subject(reply_subject, "Lightnovel Crawler Invitation")
        body = emails.invite_template().render(
            inviter_name=inviter_name,
            link=link,
            token=token,
            signup_url=signup_url,
        )
        self.send(
            email,
            subject,
            body,
            in_reply_to=in_reply_to,
            references=references,
        )

    def send_account_exists(
        self,
        email: str,
        *,
        reply_subject: str | None = None,
        in_reply_to: str | None = None,
        references: str | None = None,
    ):
        base_url = ctx.config.server.base_url
        subject = _reply_subject(reply_subject, "Your Lightnovel Crawler account")
        body = emails.account_exists_template().render(
            email=email,
            login_url=f"{base_url}/login",
            reset_url=f"{base_url}/forgot-password",
        )
        self.send(
            email,
            subject,
            body,
            in_reply_to=in_reply_to,
            references=references,
        )

    def send_otp(self, email: str, otp: str):
        subject = f"OTP ({otp})"
        body = emails.otp_template().render(otp=otp)
        self.send(email, subject, body)

    def send_reset_password_link(self, email: str, link: str):
        subject = "Reset Password"
        body = emails.repass_template().render(link=link)
        self.send(email, subject, body)

    def send_full_novel_job_success(self, user: User, job: Job):
        novel_id = job.extra.get("novel_id")
        if not novel_id:
            return

        novel = ctx.novels.get(novel_id)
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

        self.send(user.email, novel_title, body)

    def send_job_report(self, user: User, job: Job):
        base_url = ctx.config.server.base_url
        job_url = f"{base_url}/job/{job.id}"
        error = (job.error or "").strip()
        job_type = job.type.name.lower().replace("_", " ").title()
        job_status = job.status.name.lower().replace("_", " ").title()
        subject = f"{job_status}: {job_type}"
        body = emails.job_status_template().render(
            failure=error,
            job_url=job_url,
            job_type=job_type,
            job_status=job_status,
            job_title=job.job_title,
            is_running=job.status == JobStatus.RUNNING,
            is_success=job.status == JobStatus.SUCCESS,
            is_canceled=job.status == JobStatus.CANCELED,
            is_failed=job.status == JobStatus.FAILED,
        )
        self.send(user.email, subject, body)

    # ------------------------------------------------------------------
    # IMAP inbox listener
    # ------------------------------------------------------------------

    def _run_imap(self, signal: Event):
        """Outer reconnect loop: exponential backoff, gives up after a few failures."""
        imap_server = ctx.config.mail.imap_server
        imap_port = ctx.config.mail.imap_port
        imap_user = ctx.config.mail.imap_username
        imap_pass = ctx.config.mail.imap_password
        imap_folder = ctx.config.mail.imap_folder
        if not all([imap_server, imap_port, imap_user, imap_pass]):
            raise ServerErrors.imap_server_login_fail.with_extra("missing config")

        delay, retries = _IMAP_BACKOFF_BASE, 0
        max_retry, max_delay = _IMAP_MAX_RETRIES, _IMAP_BACKOFF_MAX
        while not signal.is_set():
            try:
                server = MailBoxUnencrypted(imap_server, imap_port)
                if ctx.config.mail.imap_starttls:
                    server.client.starttls()
                with server.login(imap_user, imap_pass, imap_folder) as mb:
                    logger.info("Mailbox connected. Listenting for incoming emails...")
                    delay, retries = _IMAP_BACKOFF_BASE, 0
                    self._idle_loop(mb, signal)
            except Exception:
                retries += 1
                if retries > max_retry:
                    logger.critical(f"IMAP: {retries} consecutive failures, giving up")
                    return
                logger.exception(f"IMAP: attempt {retries}/{max_retry}, retrying in {delay}s")
                signal.wait(delay)
                delay = min(delay * 2, max_delay)

    def _idle_loop(self, mb: MailBox | MailBoxUnencrypted, signal: Event):
        """Inner per-connection loop: polls IDLE until signal or connection drops."""
        next_scan = 0.0
        failed: set[str | None] = set()
        while not signal.is_set():
            if mb.idle.wait(timeout=3):
                failed.clear()
            elif time.monotonic() < next_scan:
                continue
            for msg in mb.fetch(AND(seen=False), mark_seen=False):
                if msg.uid not in failed and not self._handle_incoming(mb, msg):
                    failed.add(msg.uid)
            next_scan = time.monotonic() + _IMAP_SCAN_INTERVAL

    def _handle_incoming(self, mb: MailBox | MailBoxUnencrypted, msg: MailMessage) -> bool:
        """Answer *msg* and mark it as read. False when it is left unread."""
        sender = msg.from_
        if not sender or not msg.uid:
            logger.warning(f"Something went wrong! Received null sender or uid ({msg!r})")
            return False
        if _is_automatic(msg):
            # An out-of-office note or a bounce. An answer would get another.
            logger.debug(f"Automatic email from {sender}, not answered")
            mb.flag([msg.uid], [MailMessageFlags.SEEN], True)
            return True
        if not ctx.config.mail.smtp_enabled:
            logger.debug(f"SMTP disabled, not answering {sender}")
            return False
        if MailMessageFlags.ANSWERED in msg.flags:
            logger.debug(f"Email from {sender} already had its answer")
            return False
        try:
            message_id = (msg.obj.get("Message-ID") or "").strip() or None
            references = (msg.obj.get("References") or "").strip() or None
            if ctx.users.get_user_exists(sender):
                self.send_account_exists(
                    sender,
                    reply_subject=msg.subject or None,
                    in_reply_to=message_id,
                    references=references,
                )
                logger.info(f"Told {sender} that the account exists")
            else:
                ctx.users.send_invite_email(
                    ctx.users.get_admin(),
                    sender,
                    reply_subject=msg.subject or None,
                    in_reply_to=message_id,
                    references=references,
                )
                logger.info(f"Sent {sender} a new invitation")
            mb.flag([msg.uid], [MailMessageFlags.SEEN, MailMessageFlags.ANSWERED], True)
            return True
        except Exception as e:
            logger.error(
                f"Failed to answer {sender}. {e!r}",
                exc_info=ctx.logger.is_debug,
            )
            return False
