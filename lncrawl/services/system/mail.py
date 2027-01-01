from __future__ import annotations

import logging
from threading import Event, Thread
import time

from imap_tools import AND, MailBox, MailBoxUnencrypted, MailMessage, MailMessageFlags

from ...context import ctx
from ...exceptions import ServerErrors
from ...utils.event_lock import EventLock
from ..accounts.user_mails import send_account_exists
from .mail_sender import MailSender

logger = logging.getLogger(__name__)

_IMAP_BACKOFF_BASE = 5
_IMAP_BACKOFF_MAX = 300
_IMAP_MAX_RETRIES = 10
_IMAP_SCAN_INTERVAL = 30


def _is_automatic(msg: MailMessage) -> bool:
    """Whether a program sent the mail, such as an out-of-office note or a bounce."""
    auto = (msg.obj.get("Auto-Submitted") or "").strip().lower()
    if auto and auto != "no":
        return True
    precedence = (msg.obj.get("Precedence") or "").strip().lower()
    return precedence in ("bulk", "junk", "list", "auto_reply")


class MailService(MailSender):
    def __init__(self) -> None:
        super().__init__()
        self._imap_lock: Event
        self._imap_listener: Thread

    def start(self):
        if self._smtp_lock.is_aborted:
            self._smtp_lock = EventLock()
        self._reconnect = True  # the settings may be others now
        if ctx.config.mail.imap_enabled:
            logger.info("Starting Mailbox listener...")
            self._imap_lock = Event()
            self._imap_listener = Thread(
                target=self._run_imap,
                args=[self._imap_lock],
                daemon=True,
            )
            self._imap_listener.start()

    def close(self, restarting: bool = False):
        """Stop the listener. Mails that wait are given up, unless the app is only *restarting*."""
        if not restarting:
            self._smtp_lock.abort()
            self._drop_connection()
        if hasattr(self, "_imap_lock"):
            self._imap_lock.set()
        if hasattr(self, "_imap_listener"):
            self._imap_listener.join(timeout=5)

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
                send_account_exists(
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
