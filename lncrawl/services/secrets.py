import builtins
import logging
import re
from typing import Any

from cryptography.fernet import Fernet
from scraper import extract_host
from sqlmodel import and_, col, func, select

from ..context import ctx
from ..dao import Secret
from ..exceptions import ServerError, ServerErrors
from ..server.models import LoginData, Paginated, SiteLogin
from ..utils.time_utils import current_timestamp

SECRET_KEY_ID = "--server-secret-key--"
SITE_LOGIN_PREFIX = "site-login:"
logger = logging.getLogger(__name__)

_HOST = re.compile(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+(:\d+)?")


class SecretService:
    def __init__(self) -> None:
        self._secret_key: bytes | None = None

    def setup_secret(self) -> None:
        admin = ctx.users.get_admin()
        with ctx.db.session() as sess:
            secret = sess.get(Secret, SECRET_KEY_ID)
            if not secret:
                logger.info("Creating secret key")
                value = Fernet.generate_key()
                secret = Secret(
                    name=SECRET_KEY_ID,
                    user_id=admin.id,
                    value=value,
                )
                sess.add(secret)
                sess.commit()
        self._secret_key = secret.value
        self._adopt_shared_logins(admin.id)

    def get_secret_key(self) -> bytes:
        if not self._secret_key:
            self.setup_secret()
            assert self._secret_key
        return self._secret_key

    def encrypt(self, value: bytes) -> bytes:
        key = self.get_secret_key()
        return Fernet(key).encrypt(value)

    def decrypt(self, value: bytes) -> bytes:
        key = self.get_secret_key()
        return Fernet(key).decrypt(value)

    def list(
        self,
        user_id: str,
        offset: int = 0,
        limit: int = 20,
        search: str = "",
    ) -> Paginated[Secret]:
        with ctx.db.session() as sess:
            stmt = select(Secret)
            cnt = select(func.count()).select_from(Secret)

            # Apply filter
            conditions: list[Any] = []
            conditions.append(Secret.user_id == user_id)
            conditions.append(Secret.name != SECRET_KEY_ID)
            if search:
                conditions.append(col(Secret.name).ilike(f"%{search}%"))

            if conditions:
                cnd = and_(*conditions)
                stmt = stmt.where(cnd)
                cnt = cnt.where(cnd)

            # Apply sorting
            stmt = stmt.order_by(col(Secret.created_at).desc())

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

    def add(
        self,
        user_id: str,
        name: str,
        value: str,
    ) -> Secret:
        if name == SECRET_KEY_ID:
            raise ServerErrors.invalid_input
        with ctx.db.session() as sess:
            secret = Secret(
                name=name,
                user_id=user_id,
                value=self.encrypt(value.encode()),
            )
            sess.add(secret)
            sess.commit()
            return secret

    def get(self, user_id: str, name: str) -> Secret:
        if name == SECRET_KEY_ID:
            raise ServerErrors.no_such_secret
        with ctx.db.session() as sess:
            secret = sess.get(Secret, name)
            if not secret or secret.user_id != user_id:
                raise ServerErrors.no_such_secret
            return secret

    def delete(self, user_id: str, name: str) -> None:
        if name == SECRET_KEY_ID:
            return
        with ctx.db.session() as sess:
            secret = sess.get(Secret, name)
            if not secret or secret.user_id != user_id:
                return
            sess.delete(secret)
            sess.commit()

    def get_value(self, user_id: str, name: str) -> str | None:
        try:
            secret = self.get(user_id, name)
            return self.decrypt(secret.value).decode()
        except Exception:
            return None

    # ------------------------------------------------------------------ #
    #                             Site logins                            #
    # ------------------------------------------------------------------ #
    #
    # Each user's own, and used only for that user's downloads. A login can spend what the
    # account holds, such as the keys and karma that unlock a chapter, so nobody else's job may
    # use it. The name holds the owner as well as the site, because the name is the key.
    # What a login downloads is still stored once for the novel, and every user can read it.

    def list_site_logins(self, user_id: str) -> builtins.list[SiteLogin]:
        prefix = _login_name(user_id, "")
        with ctx.db.session() as sess:
            secrets = sess.exec(
                select(Secret)
                .where(Secret.user_id == user_id)
                .where(col(Secret.name).startswith(prefix, autoescape=True))
                .order_by(col(Secret.name))
            ).all()
        logins: builtins.list[SiteLogin] = []
        for secret in secrets:
            login = self._read_login(secret)
            if login:
                logins.append(
                    SiteLogin(
                        host=secret.name[len(prefix) :],
                        username=login.username,
                        saved_at=secret.created_at,
                    )
                )
        return logins

    def set_site_login(self, user_id: str, host: str, login: LoginData) -> SiteLogin:
        host = _site_host(host)
        if not _HOST.fullmatch(host) or not login.username or not login.password:
            raise ServerErrors.invalid_input
        # Any user can save one, so only for a site that has a use for it.
        try:
            can_login = ctx.sources.get_source(host).can_login
        except ServerError:
            can_login = False
        if not can_login:
            raise ServerErrors.invalid_input.with_extra(f"{host} has no login")
        value = self.encrypt(login.model_dump_json().encode())
        with ctx.db.session() as sess:
            secret = sess.get(Secret, _login_name(user_id, host))
            if secret:
                secret.value = value
                secret.created_at = current_timestamp()
            else:
                secret = Secret(name=_login_name(user_id, host), user_id=user_id, value=value)
            sess.add(secret)
            sess.commit()
            return SiteLogin(host=host, username=login.username, saved_at=secret.created_at)

    def delete_site_login(self, user_id: str, host: str) -> None:
        with ctx.db.session() as sess:
            secret = sess.get(Secret, _login_name(user_id, _site_host(host)))
            if secret and secret.user_id == user_id:
                sess.delete(secret)
                sess.commit()

    def site_login(self, user_id: str, url: str) -> LoginData | None:
        """The login *user_id* saved for the site of *url*, if there is one."""
        host = _site_host(url)
        if not host:
            return None
        with ctx.db.session() as sess:
            secret = sess.get(Secret, _login_name(user_id, host))
        if not secret or secret.user_id != user_id:
            return None
        return self._read_login(secret)

    def _adopt_shared_logins(self, admin_id: str) -> None:
        # Older versions kept one login for a site, for every user, as `site-login:{host}`.
        # It was the administrator who saved it, so it becomes theirs. This runs at every start,
        # not as a migration, because a SQLite database never runs one; and so a login saved by
        # an older version run again on this database is taken in too.
        with ctx.db.session() as sess:
            shared = sess.exec(
                select(Secret)
                .where(col(Secret.name).startswith(SITE_LOGIN_PREFIX, autoescape=True))
                .where(col(Secret.name).not_like("%/%"))
            ).all()
            if not shared:
                return
            for secret in shared:
                name = _login_name(admin_id, secret.name[len(SITE_LOGIN_PREFIX) :])
                own = sess.get(Secret, name)
                if not own:
                    sess.add(
                        Secret(
                            name=name,
                            user_id=admin_id,
                            value=secret.value,
                            created_at=secret.created_at,
                        )
                    )
                elif secret.created_at > own.created_at:
                    own.value = secret.value
                    own.created_at = secret.created_at
                    sess.add(own)
                sess.delete(secret)
            sess.commit()
            logger.info(f"Gave {len(shared)} shared site logins to the administrator")

    def _read_login(self, secret: Secret) -> LoginData | None:
        # A value that cannot be read was written with another key. It is skipped, not raised,
        # so that one lost login does not stop a download or empty the list.
        try:
            return LoginData.model_validate_json(self.decrypt(secret.value))
        except Exception:
            logger.warning(f"The login saved as '{secret.name}' cannot be read")
            return None


def _site_host(url_or_host: str) -> str:
    return (extract_host(url_or_host.strip()) or "").lower()


def _login_name(user_id: str, host: str) -> str:
    # A host holds no `/`, so the owner and the site cannot run into each other.
    return f"{SITE_LOGIN_PREFIX}{user_id}/{host}"
