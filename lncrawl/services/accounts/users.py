import builtins
import hashlib
import hmac
import secrets
from urllib.parse import urlencode

from sqlalchemy.exc import IntegrityError
import sqlmodel as sq

from ...context import ctx
from ...dao import User, UserToken
from ...exceptions import ServerError, ServerErrors
from ...server.models import CreateRequest, SignupRequest
from ...utils.attempts import Attempts
from ...utils.time_utils import current_timestamp
from . import user_mails
from .user_tokens import URL_TOKEN_RESET, UserTokens

#: The token that goes with a code sent by mail. With the code it proves that the address
#: is the user's, and it opens nothing.
TOKEN_USE_VERIFY = "verify"

# Reset mails wait their turn on a thread each. This is how many one account can have waiting.
_RESET_MAILS = 3
_RESET_MAILS_SECONDS = 15 * 60
# The mail says so: `assets/emails/otp.html.j2`
_CODE_MINUTES = 5
# A code is one of a million. Five tries at each of five codes an hour leave a guesser
# one chance in 40,000 an hour, and the owner of the address a mail for every code.
_CODE_TRIES = 5
_CODES_PER_HOUR = 5
# From one user, as anybody's address can be given. Administrators have no limit
_INVITATIONS_PER_HOUR = 10


class UserService(UserTokens):
    def __init__(self) -> None:
        super().__init__()
        self._codes_sent = Attempts(_CODES_PER_HOUR, 3600)
        self._invitations = Attempts(_INVITATIONS_PER_HOUR, 3600)
        self._code_tries = Attempts(_CODE_TRIES, _CODE_MINUTES * 60 + 60)
        self._reset_mails = Attempts(_RESET_MAILS, _RESET_MAILS_SECONDS)

    def reset_password(self, token: str, password: str) -> None:
        """Set a new password with the token of a reset link, and nothing but such a token.

        The link reached the mailbox, so the address is the user's: it is marked verified.
        """
        try:
            payload = self.decode_token(token)
        except ServerError as e:
            raise ServerErrors.reset_link_invalid from e
        user_id = payload.get("sub")
        if not user_id or payload.get("use") != URL_TOKEN_RESET:
            raise ServerErrors.reset_link_invalid
        with ctx.db.session() as sess:
            user = sess.get(User, user_id)
            if not user:
                raise ServerErrors.reset_link_invalid
            if not user.is_active:
                raise ServerErrors.inactive_user
            mark = str(payload.get("pwd") or "")
            if not secrets.compare_digest(mark, self._password_mark(user)):
                raise ServerErrors.reset_link_invalid
            user.password = self._passwords.hash(password)
            sess.commit()
            email = user.email
        self.set_verified(email)

    def send_otp(self, user: User) -> str:
        """Mail a code to the address of *user*. The token that is returned goes back with it."""
        if user.is_verified:
            raise ServerErrors.email_already_verified
        ctx.mail.ensure_enabled()
        if not self._codes_sent.take(user.id):
            raise ServerErrors.too_many_codes

        code = str(secrets.randbelow(1000000)).zfill(6)
        user_mails.send_otp(user.email, code)

        code_id = secrets.token_urlsafe(12)
        return self.encode_token(
            {
                "sub": user.id,
                "use": TOKEN_USE_VERIFY,
                "email": user.email,
                "jti": code_id,
                "code": self._code_print(code_id, code),
            },
            _CODE_MINUTES,
        )

    @staticmethod
    def _code_print(code_id: str, code: str) -> str:
        """What a token holds of its code.

        Made with the key of the server. Without it nobody can tell which of the million
        codes fits, so every guess has to be sent here, where they are counted.
        """
        key = ctx.secrets.get_token_key()
        return hmac.new(key, f"email-code:{code_id}:{code}".encode(), hashlib.sha256).hexdigest()

    def verify_otp(self, token: str, code: str) -> None:
        try:
            payload = self.decode_token(token)
        except ServerError as e:
            raise ServerErrors.code_expired from e
        user_id = payload.get("sub")
        code_id = payload.get("jti")
        if payload.get("use") != TOKEN_USE_VERIFY or not user_id or not code_id:
            raise ServerErrors.code_expired

        if not self._code_tries.take(str(code_id)):
            raise ServerErrors.too_many_wrong_codes
        print_ = self._code_print(str(code_id), code.strip())
        if not secrets.compare_digest(print_, str(payload.get("code") or "")):
            raise ServerErrors.wrong_otp

        user = self.get(user_id)
        if user.email != payload.get("email"):
            raise ServerErrors.code_expired
        self.set_verified(user.email)

    def send_password_reset_link(self, email: str) -> None:
        """Mail a reset link to *email*, if an account that is in use has that address.

        Anybody can ask, so the caller is told nothing: not whether there is an account,
        and not by how long this takes or whether the mail could be sent.
        """
        with ctx.db.session() as sess:
            user = self._find_by_email(sess, email)
        if not user or not user.is_active:
            return
        if not self._reset_mails.take(user.id):
            return

        token = self.generate_reset_token(user)
        base_url = ctx.config.server.base_url
        link = f"{base_url}/reset-password?token={token}"
        # To the address of the account, which can differ from what was typed
        ctx.mail.in_background(lambda: user_mails.send_reset_password_link(user.email, link))

    def get_user_exists(self, email: str) -> bool:
        with ctx.db.session() as sess:
            return self._find_by_email(sess, email) is not None

    def invite(self, inviter: User, email: str) -> None:
        """Mail an invitation of *inviter* to *email*.

        Who has an account already is told so, in a mail too, and the inviter is told
        nothing of it: the answer would say whose address is on this server.
        """
        ctx.mail.ensure_enabled()
        if not inviter.is_admin and not self._invitations.take(inviter.id):
            raise ServerErrors.too_many_invitations
        if self.get_user_exists(email):
            user_mails.send_account_exists(email)
        else:
            self.send_invite_email(inviter, email)

    def send_invite_email(
        self,
        inviter: User,
        recipient_email: str,
        *,
        reply_subject: str | None = None,
        in_reply_to: str | None = None,
        references: str | None = None,
    ) -> None:
        token = self.get_signup_token(inviter)
        base_url = ctx.config.server.base_url
        search = urlencode({"referrer": token, "email": recipient_email})
        link = f"{base_url}/signup?{search}"
        inviter_name = inviter.name or inviter.email
        user_mails.send_invite(
            recipient_email,
            inviter_name,
            link,
            token=token,
            signup_url=f"{base_url}/signup",
            reply_subject=reply_subject,
            in_reply_to=in_reply_to,
            references=references,
        )

    def get_signup_token(self, user: User) -> str:
        day = 24 * 3600 * 1000
        now = current_timestamp()
        with ctx.db.session() as sess:
            # check for existing token
            latest_token = sess.exec(
                sq.select(UserToken)
                .where(UserToken.user_id == user.id)
                .order_by(sq.desc(UserToken.expires_at))
            ).first()
            if latest_token and latest_token.expires_at > now + 3 * day:
                return latest_token.token

            # create new token
            for _ in range(10):  # try multiple times in case of duplicate token
                try:
                    user_token = UserToken(
                        user_id=user.id,
                        expires_at=now + 15 * day,
                    )
                    sess.add(user_token)  # fails here on duplicate token
                    sess.commit()
                    return user_token.token
                except IntegrityError:
                    continue
            raise ServerErrors.server_error  # unlikely to reach

    def verify_user_token(self, token: str) -> User:
        with ctx.db.session() as sess:
            user_token = sess.get(UserToken, token)
            if not user_token:
                raise ServerErrors.token_invalid

        if user_token.expires_at < current_timestamp():
            raise ServerErrors.token_expired

        user = self.get(user_token.user_id)
        if not user.is_active:
            raise ServerErrors.inactive_user

        return user

    def list_user_tokens(self, user_id: str) -> builtins.list[UserToken]:
        with ctx.db.session() as sess:
            tokens = sess.exec(
                sq.select(UserToken)
                .where(UserToken.user_id == user_id)
                .order_by(sq.desc(UserToken.expires_at))
            ).all()
            return list(tokens)

    def signup(self, body: SignupRequest):
        referrer = self.verify_user_token(body.referrer)
        request = CreateRequest(
            name=body.name,
            email=body.email,
            password=body.password,
            referrer_id=referrer.id,
        )
        return self.create(request)
