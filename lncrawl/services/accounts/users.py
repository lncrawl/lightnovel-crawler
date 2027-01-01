import builtins
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from functools import cached_property
import hashlib
import hmac
import logging
import secrets
from typing import Any
from urllib.parse import urlencode

from sqlalchemy.exc import IntegrityError
import sqlmodel as sq

from ...config import DEFAULT_ADMIN_PASSWORD
from ...context import ctx
from ...dao import Announcement, NotificationItem, User, UserRole, UserTier, UserToken
from ...exceptions import ServerError, ServerErrors
from ...server.models import (
    CreateRequest,
    LoginRequest,
    Paginated,
    PasswordUpdateRequest,
    SignupRequest,
    UpdateRequest,
)
from ...utils.attempts import Attempts
from ...utils.time_utils import current_timestamp
from .passwords import Passwords

logger = logging.getLogger(__name__)

#: What a token made for an address can open: the files under `/static` and the site
#: icons of `/api/meta/favicon`.
URL_TOKEN_STATIC = "static"
#: The token in the link of a password reset mail. It sets a new password and nothing else.
URL_TOKEN_RESET = "reset"

#: The token that goes with a code sent by mail. With the code it proves that the address
#: is the user's, and it opens nothing.
TOKEN_USE_VERIFY = "verify"

# Not a setting: one that the key does not fit would stop every sign-in
_TOKEN_ALGORITHM = "HS256"

_STATIC_TOKEN_WINDOW = 6 * 3600
# A mail is opened days after it was sent
_MAIL_TOKEN_SECONDS = 30 * 24 * 3600
# The mail says so: `assets/emails/repass.html.j2`
_RESET_TOKEN_SECONDS = 5 * 60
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
# From one address on the internet. The error says so: `too_many_wrong_passwords`
_WRONG_PASSWORDS = 10
_WRONG_PASSWORDS_SECONDS = 15 * 60


class UserService:
    def __init__(self) -> None:
        self._admin: User | None = None
        self._default_password_refused = False
        self._codes_sent = Attempts(_CODES_PER_HOUR, 3600)
        self._invitations = Attempts(_INVITATIONS_PER_HOUR, 3600)
        self._code_tries = Attempts(_CODE_TRIES, _CODE_MINUTES * 60 + 60)
        self._reset_mails = Attempts(_RESET_MAILS, _RESET_MAILS_SECONDS)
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

    def send_otp(self, user: User) -> str:
        """Mail a code to the address of *user*. The token that is returned goes back with it."""
        if user.is_verified:
            raise ServerErrors.email_already_verified
        ctx.mail.ensure_enabled()
        if not self._codes_sent.take(user.id):
            raise ServerErrors.too_many_codes

        code = str(secrets.randbelow(1000000)).zfill(6)
        ctx.mail.send_otp(user.email, code)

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
        ctx.mail.in_background(lambda: ctx.mail.send_reset_password_link(user.email, link))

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
            ctx.mail.send_account_exists(email)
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
        ctx.mail.send_invite(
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
