"""The mails about an account. `ctx.mail` only sends them."""

from ...assets import emails
from ...context import ctx


def _reply_subject(received: str | None, default: str) -> str:
    """The subject of an answer to a mail with subject *received*, or *default* when it is ours."""
    subject = (received or "").strip()
    if not subject:
        return default
    return subject if subject.lower().startswith("re:") else f"Re: {subject}"


def send_invite(
    email: str,
    inviter_name: str,
    link: str,
    *,
    token: str = "",
    signup_url: str = "",
    reply_subject: str | None = None,
    in_reply_to: str | None = None,
    references: str | None = None,
) -> None:
    subject = _reply_subject(reply_subject, "Lightnovel Crawler Invitation")
    body = emails.invite_template().render(
        inviter_name=inviter_name,
        link=link,
        token=token,
        signup_url=signup_url,
    )
    ctx.mail.send(
        email,
        subject,
        body,
        in_reply_to=in_reply_to,
        references=references,
    )


def send_account_exists(
    email: str,
    *,
    reply_subject: str | None = None,
    in_reply_to: str | None = None,
    references: str | None = None,
) -> None:
    base_url = ctx.config.server.base_url
    subject = _reply_subject(reply_subject, "Your Lightnovel Crawler account")
    body = emails.account_exists_template().render(
        email=email,
        login_url=f"{base_url}/login",
        reset_url=f"{base_url}/forgot-password",
    )
    ctx.mail.send(
        email,
        subject,
        body,
        in_reply_to=in_reply_to,
        references=references,
    )


def send_otp(email: str, otp: str) -> None:
    subject = f"OTP ({otp})"
    body = emails.otp_template().render(otp=otp)
    ctx.mail.send(email, subject, body)


def send_reset_password_link(email: str, link: str) -> None:
    subject = "Reset Password"
    body = emails.repass_template().render(link=link)
    ctx.mail.send(email, subject, body)
