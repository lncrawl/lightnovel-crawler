from __future__ import annotations

from collections.abc import Callable
import contextlib
from email.mime.text import MIMEText
from functools import cached_property
import logging
from smtplib import SMTP, SMTPServerDisconnected
from threading import Thread

import lxml.etree
import lxml.html

from ...context import ctx
from ...exceptions import ServerError, ServerErrors
from ...utils.event_lock import EventLock

logger = logging.getLogger(__name__)


def _header_safe(value: str, *, max_length: int = 998) -> str:
    """Strip CR/LF and other control characters from a header value.

    Reply threading reuses the incoming Subject / Message-ID verbatim; an RFC2047
    encoded-word can decode to bytes with embedded newlines, which makes
    `msg.as_string()` raise and (since the message is only flagged on success) wedges
    the invite handler into an endless reprocess loop. Sanitizing keeps assembly safe.
    """
    cleaned = "".join(c for c in value if c == "\t" or (c >= " " and c != "\x7f"))
    return cleaned.strip()[:max_length]


class MailSender:
    """Sends every mail of the app."""

    def __init__(self) -> None:
        self._smtp_lock = EventLock()
        self._reconnect = False

    @property
    def sender(self) -> str:
        return ctx.config.mail.smtp_sender or ctx.config.mail.smtp_username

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
        if self._reconnect:
            self._reconnect = False
            self._drop_connection()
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
