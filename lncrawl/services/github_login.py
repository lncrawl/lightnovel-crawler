import logging
import secrets
import time

import httpx
from sqlalchemy.exc import IntegrityError
import sqlmodel as sq

from ..context import ctx
from ..dao import User
from ..exceptions import ServerError, ServerErrors
from ..utils import github_sponsors
from ..utils.attempts import Attempts
from ..utils.github_sponsors import GithubRefusal

logger = logging.getLogger(__name__)

#: The token a sign-in to GitHub comes back with when it is for a login. It names no
#: user, and opens nothing.
TOKEN_USE_GITHUB_LOGIN = "github-login"

# Long enough to sign in to GitHub with a second factor
_STATE_SECONDS = 10 * 60


class GithubLoginService:
    """Signs a user in with their GitHub account, in place of the password.

    It uses the OAuth app of the sponsorship settings, and needs nothing else of them. Two
    kinds of account are found: the one the GitHub account was connected to, and the one
    with the same email address when both sides have confirmed it. The second is then
    connected, so the next sign-in is of the first kind. Nobody gets a new account here.
    """

    def __init__(self) -> None:
        # A state is good for one answer of GitHub, which costs a request with the secret
        self._tries = Attempts(1, _STATE_SECONDS + 60)

    @property
    def enabled(self) -> bool:
        config = ctx.config.sponsor
        return bool(config.client_id and config.client_secret)

    def sign_in_address(self) -> str:
        """Where anybody signs in to GitHub to log in here."""
        self._ensure_enabled()
        state = ctx.users.encode_claims(
            {
                "use": TOKEN_USE_GITHUB_LOGIN,
                "exp": int(time.time()) + _STATE_SECONDS,
                "jti": secrets.token_urlsafe(16),
            }
        )
        return github_sponsors.sign_in_address(
            ctx.config.sponsor.client_id,
            self._return_address,
            state,
            github_sponsors.EMAIL_SCOPE,
        )

    def login(self, code: str, state: str) -> User:
        """The user of the GitHub account that signed in and came back with *code*.

        The state says only that this server started the sign-in. That the browser which
        comes back is the one that left is for the web app to check: it keeps the state.
        """
        self._ensure_enabled()
        try:
            claims = ctx.users.decode_token(state)
        except ServerError as e:
            raise ServerErrors.github_login_failed.with_extra(
                "The sign-in took too long. Try again."
            ) from e
        mark = claims.get("jti")
        if claims.get("use") != TOKEN_USE_GITHUB_LOGIN or not mark:
            raise ServerErrors.github_login_failed.with_extra("This is not a sign-in of GitHub")
        if not self._tries.take(str(mark)):
            raise ServerErrors.github_login_failed.with_extra(
                "This sign-in was used already. Try again."
            )

        config = ctx.config.sponsor
        try:
            number, login, email = github_sponsors.account_and_email_of_code(
                config.client_id,
                config.client_secret,
                code,
                self._return_address,
            )
        except (httpx.HTTPError, GithubRefusal, KeyError, ValueError) as e:
            logger.warning(f"GitHub did not take a sign-in: {e!r}")
            raise ServerErrors.github_login_failed.with_extra(
                "GitHub did not accept the sign-in. Try again."
            ) from e

        user, connected = self._find(number, login, email)
        if not user.is_active:
            raise ServerErrors.inactive_user
        # The tier of a sponsor at once, as when they connect on the profile
        if connected and ctx.sponsors.enabled:
            return ctx.sponsors.check(user)
        return user

    # ------------------------------------------------------------------ #

    def _find(self, number: int, login: str, email: str | None) -> tuple[User, bool]:
        """The user of a GitHub account, and whether it was connected to them just now."""
        with ctx.db.session() as sess:
            user = sess.exec(sq.select(User).where(User.github_id == number)).first()
            if user:
                # the account was renamed since
                if user.github_login != login:
                    user.github_login = login
                    sess.commit()
                    sess.refresh(user)
                return user, False

            # An address counts when its owner has confirmed it on both sides. Otherwise
            # an account made with the address of somebody else would be theirs to open,
            # with the password of who made it still working.
            if email:
                user = sess.exec(
                    sq.select(User).where(
                        sq.func.lower(User.email) == email.lower(),
                        sq.col(User.is_verified).is_(True),
                    )
                ).first()
            if not user:
                raise ServerErrors.github_no_account.with_extra(
                    "Sign in with your password, and connect GitHub on the Account page"
                )
            if user.github_id is not None:
                raise ServerErrors.github_login_failed.with_extra(
                    "Your account here is connected to another GitHub account"
                )
            user.github_id = number
            user.github_login = login
            try:
                sess.commit()
            except IntegrityError as e:
                # two sign-ins of one GitHub account at the same moment
                raise ServerErrors.github_login_failed.with_extra("Try again.") from e
            sess.refresh(user)
            return user, True

    @property
    def _return_address(self) -> str:
        """The page GitHub sends a user back to. It is the one that finishes the login."""
        return f"{ctx.config.server.base_url}/login"

    def _ensure_enabled(self) -> None:
        if not self.enabled:
            raise ServerErrors.github_login_not_set_up
