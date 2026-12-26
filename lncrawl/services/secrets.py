import builtins
import logging
import re
from typing import Any

from cryptography.fernet import Fernet
from scraper import extract_host
from sqlmodel import and_, col, func, select

from ..context import ctx
from ..dao import Secret
from ..exceptions import ServerErrors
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
    # One for a site, for the whole server. Chapters are stored once for a novel and the scraper
    # keeps one session for a site, so what one login unlocks is unlocked for every user anyway.
    # They are kept under the administrator, whose account cannot be deleted.

    def list_site_logins(self) -> builtins.list[SiteLogin]:
        with ctx.db.session() as sess:
            secrets = sess.exec(
                select(Secret)
                .where(col(Secret.name).startswith(SITE_LOGIN_PREFIX, autoescape=True))
                .order_by(col(Secret.name))
            ).all()
        logins: builtins.list[SiteLogin] = []
        for secret in secrets:
            login = self._read_login(secret)
            if login:
                logins.append(
                    SiteLogin(
                        host=secret.name[len(SITE_LOGIN_PREFIX) :],
                        username=login.username,
                        saved_at=secret.created_at,
                    )
                )
        return logins

    def set_site_login(self, host: str, login: LoginData) -> SiteLogin:
        host = _site_host(host)
        if not _HOST.fullmatch(host) or not login.username or not login.password:
            raise ServerErrors.invalid_input
        value = self.encrypt(login.model_dump_json().encode())
        with ctx.db.session() as sess:
            secret = sess.get(Secret, SITE_LOGIN_PREFIX + host)
            if secret:
                secret.value = value
                secret.created_at = current_timestamp()
            else:
                secret = Secret(
                    name=SITE_LOGIN_PREFIX + host,
                    user_id=ctx.users.get_admin().id,
                    value=value,
                )
            sess.add(secret)
            sess.commit()
            return SiteLogin(host=host, username=login.username, saved_at=secret.created_at)

    def delete_site_login(self, host: str) -> None:
        with ctx.db.session() as sess:
            secret = sess.get(Secret, SITE_LOGIN_PREFIX + _site_host(host))
            if secret:
                sess.delete(secret)
                sess.commit()

    def site_login(self, url: str) -> LoginData | None:
        """The login saved for the site of *url*, if there is one."""
        host = _site_host(url)
        if not host:
            return None
        with ctx.db.session() as sess:
            secret = sess.get(Secret, SITE_LOGIN_PREFIX + host)
        return self._read_login(secret) if secret else None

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
