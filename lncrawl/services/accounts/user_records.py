from functools import cached_property
import logging
import secrets
from typing import Any

import sqlmodel as sq

from ...config import DEFAULT_ADMIN_PASSWORD
from ...context import ctx
from ...dao import Announcement, NotificationItem, User, UserRole, UserTier
from ...exceptions import ServerErrors
from ...server.models import (
    CreateRequest,
    LoginRequest,
    Paginated,
    PasswordUpdateRequest,
    UpdateRequest,
)
from ...utils.attempts import Attempts
from .passwords import Passwords

logger = logging.getLogger(__name__)

# From one address on the internet. The error says so: `too_many_wrong_passwords`
_WRONG_PASSWORDS = 10
_WRONG_PASSWORDS_SECONDS = 15 * 60


class UserRecords:
    """The accounts, and the passwords that open them."""

    def __init__(self) -> None:
        self._admin: User | None = None
        self._default_password_refused = False
        self._wrong_passwords = Attempts(_WRONG_PASSWORDS, _WRONG_PASSWORDS_SECONDS)
        self._wrong_guesses = Attempts(1, _WRONG_PASSWORDS_SECONDS)
        self._passwords = Passwords()

    @cached_property
    def _hash_of_nobody(self) -> str:
        """A hash that fits no password, to check one against when there is no user."""
        return self._passwords.hash(secrets.token_urlsafe(32))

    @staticmethod
    def _find_by_email(sess: sq.Session, email: str) -> User | None:
        """The user with that address, whatever its capitals. One written the same goes first."""
        user = sess.exec(
            sq.select(User).where(User.email == email),
        ).first()
        if user:
            return user
        return sess.exec(
            sq.select(User)
            .where(sq.func.lower(User.email) == email.lower())
            .order_by(sq.asc(User.created_at))
        ).first()

    def setup_admin(self) -> None:
        email = ctx.config.app.admin_email
        password = ctx.config.app.admin_password
        with ctx.db.session() as sess:
            user = self._find_by_email(sess, email)
            if not user:
                logger.info("Adding admin user")
                user = User(
                    email=email,
                    password=self._passwords.hash(password),
                    name="Server Admin",
                    role=UserRole.ADMIN,
                    tier=UserTier.SAGE,
                    created_at=0,
                )
                sess.add(user)
            else:
                logger.info("Updating admin user")
                if not self._passwords.check(password, user.password):
                    user.password = self._passwords.hash(password)
                user.role = UserRole.ADMIN
                user.tier = UserTier.SAGE
                user.is_active = True
            sess.commit()
        self._admin = user

    def refuse_default_password(self) -> None:
        """Stop taking the default password of the built-in administrator, in this process.

        For the desktop app, which signs its window in with a token: nobody types that password
        there, and everybody knows it. A server takes it as before. Nothing is written to the
        database, as a server may run on the same data, and its admin would be locked out.
        """
        self._default_password_refused = True

    def count(self) -> int:
        with ctx.db.session() as sess:
            return sess.scalar(sq.select(sq.func.count()).select_from(User)) or 0

    def list(
        self,
        offset: int = 0,
        limit: int = 20,
        search: str | None = None,
        is_verified: bool | None = None,
        is_active: bool | None = None,
        referrer: str | None = None,
        tier: UserTier | None = None,
        is_sponsor: bool | None = None,
    ) -> Paginated[User]:
        """Users, oldest first.

        *tier* is the tier a user has, the higher of the administrator's and the
        sponsorship's. *is_sponsor* tells those a sponsorship gives a tier from the rest.
        """
        with ctx.db.session() as sess:
            stmt = sq.select(User)
            cnt = sq.select(sq.func.count()).select_from(User)

            # Apply filters
            conditions: list[Any] = []
            if search:
                q = f"%{search}%"
                conditions.append(
                    sq.or_(
                        sq.col(User.name).ilike(q),
                        sq.col(User.email).ilike(q),
                        sq.cast(User.role, sq.String).ilike(q),
                        sq.case(
                            {t.value: t.name for t in UserTier},
                            value=sq.col(User.tier),
                        ).ilike(q),
                    )
                )
            if referrer:
                conditions.append(User.referrer_id == referrer)
            if is_verified is not None:
                conditions.append(sq.col(User.is_verified).is_(is_verified))
            if is_active is not None:
                conditions.append(sq.col(User.is_active).is_(is_active))
            if tier is not None:
                # The numbers are not the order, so "not higher" is a list of tiers
                not_higher = [t for t in UserTier if t.rank <= tier.rank]
                given, sponsored = sq.col(User.tier), sq.col(User.sponsor_tier)
                conditions.append(
                    sq.or_(
                        sq.and_(
                            given == tier,
                            sq.or_(sponsored.is_(None), sponsored.in_(not_higher)),
                        ),
                        sq.and_(sponsored == tier, given.in_(not_higher)),
                    )
                )
            if is_sponsor is not None:
                sponsored = sq.col(User.sponsor_tier)
                conditions.append(sponsored.is_not(None) if is_sponsor else sponsored.is_(None))

            if conditions:
                cnt = cnt.where(*conditions)
                stmt = stmt.where(*conditions)

            # Apply sorting
            stmt = stmt.order_by(sq.asc(User.created_at))

            # Apply pagination
            stmt = stmt.offset(offset).limit(limit)

            total = sess.exec(cnt).one()
            items = sess.exec(stmt).all()

            return Paginated(
                total=total,
                offset=offset,
                limit=limit,
                items=list(items),
            )

    def get_admin(self) -> User:
        if not self._admin:
            self.setup_admin()
            assert self._admin
        return self._admin

    def get(self, user_id: str) -> User:
        with ctx.db.session() as sess:
            user = sess.get(User, user_id)
            if not user:
                raise ServerErrors.no_such_user
            return user

    def _check_password(self, email: str, plain: str, hashed: str, address: str | None) -> bool:
        """Check a password, unless too many wrong ones came from *address* lately.

        The same wrong one counts once. An app that sends its password with every request
        goes on with the old one after a change, and would keep its owner out of the web
        app too. Without an address nothing is counted.
        """
        if address and self._wrong_passwords.is_spent(address):
            raise ServerErrors.too_many_wrong_passwords
        if self._passwords.check(plain, hashed):
            return True
        if address and self._wrong_guesses.take(self._passwords.print_of(address, email, plain)):
            counted = self._wrong_passwords.take(address)
            if counted and self._wrong_passwords.is_spent(address):
                logger.warning(f"Too many wrong passwords from {address}")
        return False

    def verify(self, creds: LoginRequest, address: str | None = None) -> User:
        """The user of a login. *address* is where it came from, to count the wrong ones by."""
        if (
            self._default_password_refused
            and creds.password == DEFAULT_ADMIN_PASSWORD
            and creds.email.lower() == ctx.config.app.admin_email.lower()
        ):
            raise ServerErrors.unauthorized
        with ctx.db.session() as sess:
            user = self._find_by_email(sess, creds.email)
        # The check can wait for its turn, so it holds no connection to the database
        if not user:
            # The answer of a wrong password, constant time
            self._check_password(creds.email, creds.password, self._hash_of_nobody, address)
            raise ServerErrors.wrong_login
        if not self._check_password(creds.email, creds.password, user.password, address):
            raise ServerErrors.wrong_login
        if not user.is_active:
            raise ServerErrors.inactive_user
        return user

    def create(self, body: CreateRequest) -> User:
        with ctx.db.session() as sess:
            if self._find_by_email(sess, body.email):
                raise ServerErrors.user_exists
            user = User(
                name=body.name,
                email=body.email,
                role=body.role,
                tier=body.tier,
                referrer_id=body.referrer_id,
                password=self._passwords.hash(body.password),
                extra={
                    "email_alerts": {
                        NotificationItem.NOVEL_SUCCESS: 1,
                        NotificationItem.ARTIFACT_SUCCESS: 1,
                    },
                },
            )
            sess.add(user)
            sess.commit()
            sess.refresh(user)
            return user

    def update(self, user_id: str, body: UpdateRequest) -> None:
        with ctx.db.session() as sess:
            user = sess.get(User, user_id)
            if not user:
                raise ServerErrors.no_such_user

            if body.name is not None:
                user.name = body.name
            if body.password is not None:
                user.password = self._passwords.hash(body.password)
            if body.role is not None:
                user.role = body.role
            if body.tier is not None:
                user.tier = body.tier
            if body.is_active is not None:
                user.is_active = body.is_active
            if body.extra is not None:
                extra = dict(user.extra)
                extra.update(body.extra)
                user.extra = extra

            sess.commit()

    def change_password(
        self,
        user: User,
        body: PasswordUpdateRequest,
        address: str | None = None,
    ) -> None:
        if not self._check_password(user.email, body.old_password, user.password, address):
            raise ServerErrors.wrong_current_password
        request = UpdateRequest(password=body.new_password)
        self.update(user.id, request)

    def remove(self, user_id: str) -> None:
        with ctx.db.session() as sess:
            user = sess.get(User, user_id)
            if user:
                sess.exec(
                    sq.update(Announcement)
                    .where(sq.col(Announcement.created_by) == user_id)
                    .values(created_by=None)
                )
                ctx.secrets.hand_over(sess, user_id)
                sess.delete(user)
                sess.commit()

    def set_verified(self, email: str) -> None:
        with ctx.db.session() as sess:
            user = sess.exec(sq.select(User).where(User.email == email)).first()
            if not user:
                raise ServerErrors.no_such_user
            if user.is_verified:
                return

            user.is_verified = True

            if "email_alerts" not in user.extra:
                extra = dict(user.extra)
                extra["email_alerts"] = {
                    NotificationItem.NOVEL_SUCCESS: 1,
                    NotificationItem.ARTIFACT_SUCCESS: 1,
                }
                user.extra = extra

            sess.commit()
