from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
import hashlib
import secrets
from typing import Any

from ...context import ctx
from ...dao import User, UserRole
from ...exceptions import ServerError, ServerErrors
from .user_records import UserRecords

#: What a token made for an address can open: the files under `/static` and the site
#: icons of `/api/meta/favicon`.
URL_TOKEN_STATIC = "static"

#: The token in the link of a password reset mail. It sets a new password and nothing else.
URL_TOKEN_RESET = "reset"

# Not a setting: one that the key does not fit would stop every sign-in
_TOKEN_ALGORITHM = "HS256"
_STATIC_TOKEN_WINDOW = 6 * 3600

# A mail is opened days after it was sent
_MAIL_TOKEN_SECONDS = 30 * 24 * 3600

# The mail says so: `assets/emails/repass.html.j2`
_RESET_TOKEN_SECONDS = 5 * 60


class UserTokens(UserRecords):
    """The tokens that stand for a user: of a login, a mail or an address."""

    def encode_token(
        self,
        payload: dict[str, Any],
        expiry_minutes: int | None = None,
    ) -> str:
        default_expiry = ctx.config.server.token_expiry_minutes
        minutes = expiry_minutes if expiry_minutes else default_expiry
        payload["exp"] = datetime.now(UTC) + timedelta(minutes=minutes)
        return self.encode_claims(payload)

    def encode_claims(self, payload: dict[str, Any]) -> str:
        """Sign *payload* as it is, with the expiry it already carries."""
        import jwt  # here, as a start in a terminal signs nothing

        return jwt.encode(payload, ctx.secrets.get_token_key(), _TOKEN_ALGORITHM)

    def decode_token(self, token: str) -> dict[str, Any]:
        import jwt

        try:
            key = ctx.secrets.get_token_key()
            return jwt.decode(token, key, algorithms=[_TOKEN_ALGORITHM])
        except Exception as e:
            raise ServerErrors.unauthorized from e

    def generate_token(
        self,
        user: User,
        expiry_minutes: int | None = None,
        scopes: list[Any] | None = None,
    ) -> str:
        token_scopes = set(scopes or [])
        token_scopes.add(user.role)
        token_scopes.add(user.tier)
        payload = {
            "sub": user.id,
            "scopes": list(token_scopes),
            "auth_time": int(datetime.now(UTC).timestamp()),
            "pwd": self._password_mark(user),
        }
        return self.encode_token(payload, expiry_minutes)

    def _is_current(self, payload: dict[str, Any], user: User) -> bool:
        """Whether a login was made for the password the user has now.

        A login names its password by a mark. When the password changes, by its owner, by
        a reset link or by an admin, every login of before stops working, so that a user
        who changes it to lock somebody out does lock them out.

        A login from before version 4.16 has no mark and is taken as it is. Such a one
        runs out by itself, in a week unless the server was set otherwise, and gets a mark
        when it is renewed. Refuse it here once those are gone.
        """
        mark = payload.get("pwd")
        if mark is None:
            return True
        return secrets.compare_digest(str(mark), self._password_mark(user))

    def generate_url_token(self, user: User, use: str) -> str:
        """A token that is safe to put in an address, because it opens only *use*.

        An address ends up in the access log of every proxy on the way, in the history of
        the browser and in whatever a user copies and shares. A login token there would
        hand over the whole account, so the web app asks for one of these instead.
        """
        if use != URL_TOKEN_STATIC:
            raise ServerErrors.forbidden
        # Cut to a fixed window, so that every request within one gets the same token.
        # The address of a file then stays the same and the browser can cache it.
        # It is valid for one to two windows.
        now = int(datetime.now(UTC).timestamp())
        exp = (now // _STATIC_TOKEN_WINDOW + 2) * _STATIC_TOKEN_WINDOW
        return self.encode_claims({"sub": user.id, "use": use, "exp": exp})

    def generate_mail_token(self, user: User) -> str:
        """A token for the download links of a mail. It opens files only, for 30 days."""
        exp = int(datetime.now(UTC).timestamp()) + _MAIL_TOKEN_SECONDS
        return self.encode_claims({"sub": user.id, "use": URL_TOKEN_STATIC, "exp": exp})

    def generate_reset_token(self, user: User) -> str:
        """A token for the link of a password reset mail. It sets a new password, once.

        It is not a login: whoever reads the link in a mailbox, a log or a history gets
        nothing else with it. It names the password it was sent for, so it is spent when
        that password is gone, by this link or any other way.
        """
        exp = int(datetime.now(UTC).timestamp()) + _RESET_TOKEN_SECONDS
        return self.encode_claims(
            {
                "sub": user.id,
                "use": URL_TOKEN_RESET,
                # for the page that asks for the new password, to show whose it is
                "email": user.email,
                "pwd": self._password_mark(user),
                "exp": exp,
            }
        )

    @staticmethod
    def _password_mark(user: User) -> str:
        """A short print of the stored hash. It changes with the password and tells nothing of it."""
        return hashlib.sha256(user.password.encode()).hexdigest()[:16]

    def verify_url_token(self, token: str, use: str) -> User:
        payload = self.decode_token(token)
        user_id = payload.get("sub")
        if not user_id or payload.get("use") != use:
            raise ServerErrors.unauthorized
        return self.get(user_id)

    def refresh_token(self, token: str) -> str | None:
        payload = self.decode_token(token)
        user_id = payload.get("sub")
        if not user_id or payload.get("use"):
            return None

        # Absolute session cap: no renew if the original sign-in is too old
        auth_time = payload.get("auth_time")
        max_lifetime = ctx.config.server.session_max_lifetime_minutes
        if auth_time and max_lifetime:
            age_minutes = (datetime.now(UTC).timestamp() - auth_time) / 60
            if age_minutes > max_lifetime:
                return None

        try:
            user = self.get(user_id)
        except ServerError:
            return None
        if not user.is_active or not self._is_current(payload, user):
            return None
        return self._renew(payload, user)

    def _renew(self, payload: dict[str, Any], user: User) -> str:
        """The same sign-in for a new while, as the user is now."""
        prior_scopes = set(payload.get("scopes", []))
        token_scopes: set[Any] = {s for s in prior_scopes if s == UserRole.LOCAL}
        token_scopes.add(user.role)
        token_scopes.add(user.tier)
        new_payload = {
            "sub": user.id,
            "scopes": list(token_scopes),
            "auth_time": payload.get("auth_time"),
            "pwd": self._password_mark(user),
        }
        return self.encode_token(new_payload)

    def renew_after_password_change(self, token: str) -> str | None:
        """A login in place of *token*, for the session that has just changed its password.

        The change ends every login of before, and that includes the one it was made with.
        Only for a token that was checked before the change: this does not look at its mark.
        """
        payload = self.decode_token(token)
        user_id = payload.get("sub")
        if not user_id or payload.get("use"):
            return None
        return self._renew(payload, self.get(user_id))

    def verify_token(self, token: str, required_scopes: Iterable[str] = ()) -> User:
        payload = self.decode_token(token)
        user_id = payload.get("sub")
        token_scopes = payload.get("scopes", [])
        # A token made for an address opens what it names and nothing else
        if not user_id or payload.get("use"):
            raise ServerErrors.unauthorized
        if any(scope not in token_scopes for scope in required_scopes):
            raise ServerErrors.forbidden
        with ctx.db.session() as sess:
            user = sess.get(User, user_id)
        # Not `no_such_user`, which is about a user that a page asks for
        if not user or not self._is_current(payload, user):
            raise ServerErrors.unauthorized
        return user
