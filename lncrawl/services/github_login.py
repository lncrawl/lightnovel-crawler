import logging
import secrets
import time

import httpx
from sqlalchemy.exc import IntegrityError
import sqlmodel as sq

from ..context import ctx
from ..dao import User
from ..exceptions import ServerError, ServerErrors
from ..server.models import CreateRequest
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
    connected, so the next sign-in is of the first kind.

    A sponsor always gets in, once the rest of those settings is filled in. The word of
    GitHub is enough for their address, and without an account they get a new one.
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
        # Only the address that GitHub has confirmed. Another one may be somebody else's,
        # whose own sign-in would then be taken to this account.
        if (
            not user.is_verified
            and user.sponsor_tier is not None
            and email
            and user.email.lower() == email.lower()
        ):
            ctx.users.set_verified(user.email)
            return ctx.users.get(user.id)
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

            if email:
                user = sess.exec(
                    sq.select(User)
                    .where(sq.func.lower(User.email) == email.lower())
                    .order_by(sq.col(User.is_verified).desc())
                ).first()

        if user and not user.is_active:
            raise ServerErrors.inactive_user
        if user and user.github_id is not None:
            raise ServerErrors.github_login_failed.with_extra(
                "Your account here is connected to another GitHub account"
            )
        # GitHub may be asked for the sponsors now, so no session is open
        if not user or not user.is_verified:
            user = self._admit_sponsor(user, number, login, email)

        with ctx.db.session() as sess:
            row = sess.get(User, user.id)
            if not row:
                raise ServerErrors.no_such_user
            row.github_id = number
            row.github_login = login
            try:
                sess.commit()
            except IntegrityError as e:
                # two sign-ins of one GitHub account at the same moment
                raise ServerErrors.github_login_failed.with_extra("Try again.") from e
            sess.refresh(row)
            return row, True

    def _admit_sponsor(
        self,
        user: User | None,
        number: int,
        login: str,
        email: str | None,
    ) -> User:
        """An account with a confirmed address for a GitHub account that sponsors.

        *user* is the one with the same address, which nobody has confirmed here. Without
        one a new account is made. Who does not sponsor is refused.
        """
        # The address of the built-in administrator is only a setting. If it belongs to a
        # stranger, a sponsorship must not hand them the server.
        if (user and user.is_admin) or not self._is_sponsor(number):
            raise ServerErrors.github_no_account.with_extra(
                "Sign in with your password, and connect GitHub on the Account page"
            )
        if not email:
            raise ServerErrors.github_login_failed.with_extra(
                "A new account needs an email address. Confirm yours on GitHub, and try again."
            )

        # The password of an account that exists is left for its user to change
        if not user:
            password = secrets.token_urlsafe(32)
            user = ctx.users.create(CreateRequest(name=login, email=email, password=password))
            logger.info(f"Made an account for the sponsor @{login}")
        ctx.users.set_verified(user.email)
        return user

    def _is_sponsor(self, number: int) -> bool:
        """Whether the sponsorship of a GitHub account gives a tier now."""
        if not ctx.sponsors.enabled:
            return False
        try:
            return ctx.sponsors.tier_of_account(number) is not None
        except Exception as e:
            logger.warning(f"Could not read the sponsors: {e!r}")
            raise ServerErrors.github_login_failed.with_extra(
                "Could not look for your sponsorship on GitHub. Try again."
            ) from e

    @property
    def _return_address(self) -> str:
        """The page GitHub sends a user back to. It is the one that finishes the login."""
        return f"{ctx.config.server.base_url}/login"

    def _ensure_enabled(self) -> None:
        if not self.enabled:
            raise ServerErrors.github_login_not_set_up
