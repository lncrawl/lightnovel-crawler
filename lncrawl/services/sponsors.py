import logging
from threading import Event, Lock, Thread
import time

import httpx
from sqlalchemy.exc import IntegrityError
import sqlmodel as sq

from ..context import ctx
from ..dao import User, UserTier
from ..exceptions import ServerError, ServerErrors
from ..server.models import SponsorInfo, SponsorStep
from ..utils import github_sponsors
from ..utils.attempts import Attempts
from ..utils.github_sponsors import GithubRefusal

logger = logging.getLogger(__name__)

#: The token a sign-in to GitHub comes back with. It says who started the sign-in, and
#: opens nothing.
TOKEN_USE_GITHUB = "github"

# Long enough to sign in to GitHub with a second factor
_STATE_SECONDS = 10 * 60
# A new sponsor is seen at once, by the button on the profile. This is how long one who
# stopped keeps the tier, and GitHub is asked for a page of a hundred each time.
_POLL_SECONDS = 10 * 60
# What a user asks for is answered from the last list when it is this new
_FRESH_SECONDS = 60
# Each is a sign-in that GitHub is asked about with the secret of this server
_CONNECTS_PER_HOUR = 10


class SponsorService:
    """Gives users the tier of their sponsorship on GitHub.

    A user connects a GitHub account by signing in to it, which proves that it is theirs.
    The server reads the sponsors of the account in the settings with the token of an
    owner, and writes the tier each connected user gets to `User.sponsor_tier`. The tier
    an administrator gave is another column and is never touched here.
    """

    def __init__(self) -> None:
        self._connects = Attempts(_CONNECTS_PER_HOUR, 3600)
        # One reader of the list at a time: the others wait and use what it got
        self._lock = Lock()
        self._amounts: dict[int, int] | None = None
        self._read_at = 0.0
        self._stop = Event()
        self._thread: Thread | None = None

    @property
    def enabled(self) -> bool:
        config = ctx.config.sponsor
        return bool(config.account and config.client_id and config.client_secret and config.token)

    def info(self) -> SponsorInfo:
        account = ctx.config.sponsor.account
        return SponsorInfo(
            enabled=self.enabled,
            account=account,
            url=github_sponsors.sponsors_page(account),
            steps=[SponsorStep(tier=tier, amount=amount) for tier, amount in self._steps()],
        )

    def tier_for(self, dollars: int) -> UserTier | None:
        """The highest tier that *dollars* a month give, if any."""
        found: UserTier | None = None
        for tier, amount in self._steps():
            if dollars >= amount:
                found = tier
        return found

    def sign_in_address(self, user: User) -> str:
        """Where *user* signs in to GitHub to connect an account."""
        self._ensure_enabled()
        config = ctx.config.sponsor
        state = ctx.users.encode_claims(
            {
                "sub": user.id,
                "use": TOKEN_USE_GITHUB,
                "exp": int(time.time()) + _STATE_SECONDS,
            }
        )
        return github_sponsors.sign_in_address(config.client_id, self._return_address, state)

    def connect(self, user: User, code: str, state: str) -> User:
        """Connect the GitHub account that signed in and came back with *code*.

        *state* has to be the one made for *user*. The address GitHub comes back to can be
        opened by anybody who is given a link to it: without this, a sponsor who follows
        such a link would connect their account to the user who made it.
        """
        self._ensure_enabled()
        try:
            claims = ctx.users.decode_token(state)
        except ServerError as e:
            raise ServerErrors.github_connect_failed.with_extra(
                "The sign-in took too long. Try again."
            ) from e
        if claims.get("use") != TOKEN_USE_GITHUB or claims.get("sub") != user.id:
            raise ServerErrors.github_connect_failed.with_extra(
                "The sign-in was started by another user"
            )
        if not self._connects.take(user.id):
            raise ServerErrors.rate_limit.with_extra("Too many tries. Try again in an hour.")

        config = ctx.config.sponsor
        try:
            number, login = github_sponsors.account_of_code(
                config.client_id,
                config.client_secret,
                code,
                self._return_address,
            )
        except (httpx.HTTPError, GithubRefusal, KeyError, ValueError) as e:
            logger.warning(f"GitHub did not take a sign-in: {e!r}")
            raise ServerErrors.github_connect_failed.with_extra(
                "GitHub did not accept the sign-in. Try again."
            ) from e

        with ctx.db.session() as sess:
            taken = sess.exec(
                sq.select(User.id).where(User.github_id == number, User.id != user.id)
            ).first()
            if taken:
                raise ServerErrors.github_account_taken
            row = sess.get(User, user.id)
            if not row:
                raise ServerErrors.no_such_user
            row.github_id = number
            row.github_login = login
            row.sponsor_tier = None
            try:
                sess.commit()
            except IntegrityError as e:
                # two users at the same moment
                raise ServerErrors.github_account_taken from e
        return self.check(user)

    def disconnect(self, user: User) -> User:
        """Forget the GitHub account of *user*, and with it the tier its sponsorship gives."""
        with ctx.db.session() as sess:
            row = sess.get(User, user.id)
            if not row:
                raise ServerErrors.no_such_user
            row.github_id = None
            row.github_login = None
            row.sponsor_tier = None
            sess.commit()
            sess.refresh(row)
            return row

    def check(self, user: User) -> User:
        """*user* as they are after a look at the sponsors, for one who has just become one.

        Never fails because of GitHub: the tier then stays as it was until the next look.
        """
        if self.enabled:
            try:
                self.sync(max_age=_FRESH_SECONDS)
            except Exception as e:
                logger.warning(f"Could not read the sponsors: {e!r}")
        return ctx.users.get(user.id)

    def sync(self, max_age: float = 0) -> None:
        """Give every connected user the tier of their sponsorship, and take it from who stopped.

        Raises when the list cannot be read, and then changes nothing: no answer from
        GitHub is not the news that nobody sponsors any more.
        """
        with self._lock:
            self._apply(self._read(max_age))

    def tier_of_account(self, number: int) -> UserTier | None:
        """The tier that a GitHub account sponsors for, whether or not a user is connected to it.

        Raises when the list cannot be read, which does not mean that it sponsors nothing.
        """
        with self._lock:
            return self.tier_for(self._read(_FRESH_SECONDS).get(number, 0))

    def start(self) -> None:
        """Keep the tiers up to date for as long as the server runs."""
        if self._thread:
            return
        # With a signal of its own, or one that is late to stop goes on after a restart
        self._stop = Event()
        self._thread = Thread(target=self._run, args=[self._stop], name="sponsors", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread = None

    # ------------------------------------------------------------------ #

    @property
    def _return_address(self) -> str:
        """The page GitHub sends a user back to. It is the one that finishes the connection."""
        return f"{ctx.config.server.base_url}/profile"

    def _ensure_enabled(self) -> None:
        if not self.enabled:
            raise ServerErrors.sponsorship_not_set_up

    def _steps(self) -> list[tuple[UserTier, int]]:
        """The tiers a sponsorship gives with the dollars a month for each, lowest tier first."""
        config = ctx.config.sponsor
        return [
            (UserTier.BOOKWORM, config.bookworm_amount),
            (UserTier.COLLECTOR, config.collector_amount),
            (UserTier.SCHOLAR, config.scholar_amount),
            (UserTier.SAGE, config.sage_amount),
        ]

    def _read(self, max_age: float) -> dict[int, int]:
        """The dollars a month of each sponsor, from a list no older than *max_age* seconds.

        The caller holds the lock.
        """
        config = ctx.config.sponsor
        # Not `>`: the clock stands still for some milliseconds on Windows, and a
        # second look within them would get the list of the first.
        age = time.monotonic() - self._read_at
        if self._amounts is None or age >= max_age:
            self._amounts = github_sponsors.monthly_amounts(config.token, config.account)
            self._read_at = time.monotonic()
        return self._amounts

    def _apply(self, amounts: dict[int, int]) -> None:
        changed = 0
        with ctx.db.session() as sess:
            connected = sess.exec(sq.select(User).where(sq.col(User.github_id).is_not(None))).all()
            for user in connected:
                tier = self.tier_for(amounts.get(user.github_id or 0, 0))
                if user.sponsor_tier != tier:
                    user.sponsor_tier = tier
                    changed += 1
            if changed:
                sess.commit()
        if changed:
            logger.info(f"Sponsorships changed the tier of {changed} user(s).")

    def _run(self, stop: Event) -> None:
        # The settings are read each time, so the tiers follow without a restart once
        # an administrator has filled them in.
        while not stop.is_set():
            if self.enabled:
                try:
                    self.sync()
                except Exception as e:
                    logger.warning(f"Could not read the sponsors: {e!r}")
            if stop.wait(_POLL_SECONDS):
                return
