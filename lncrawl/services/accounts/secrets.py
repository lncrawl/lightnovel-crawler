import logging
from secrets import token_bytes
from typing import Any

from cryptography.fernet import Fernet
from sqlmodel import and_, col, func, select

from ...context import ctx
from ...dao import Secret
from ...exceptions import ServerErrors
from ...server.models import Paginated

SECRET_KEY_ID = "--server-secret-key--"
TOKEN_KEY_ID = "--token-signing-key--"
_SERVER_KEYS = frozenset([SECRET_KEY_ID, TOKEN_KEY_ID])

logger = logging.getLogger(__name__)


class SecretService:
    def __init__(self) -> None:
        self._secret_key: bytes | None = None
        self._token_key: bytes | None = None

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
            token_key = sess.get(Secret, TOKEN_KEY_ID)
            if not token_key:
                logger.info("Creating token signing key")
                old_secret = ctx.config.server.token_secret.encode()
                token_key = Secret(
                    name=TOKEN_KEY_ID,
                    user_id=admin.id,
                    value=old_secret or token_bytes(32),
                )
                sess.add(token_key)
                sess.commit()
            self._secret_key = secret.value
            self._token_key = token_key.value
        ctx.site_logins.adopt_shared(admin.id)

    def get_secret_key(self) -> bytes:
        if not self._secret_key:
            self.setup_secret()
            assert self._secret_key
        return self._secret_key

    def get_token_key(self) -> bytes:
        if not self._token_key:
            self.setup_secret()
            assert self._token_key
        return self._token_key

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
            conditions.append(col(Secret.name).not_in(_SERVER_KEYS))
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
        if name in _SERVER_KEYS:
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
        if name in _SERVER_KEYS:
            raise ServerErrors.no_such_secret
        with ctx.db.session() as sess:
            secret = sess.get(Secret, name)
            if not secret or secret.user_id != user_id:
                raise ServerErrors.no_such_secret
            return secret

    def delete(self, user_id: str, name: str) -> None:
        if name in _SERVER_KEYS:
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
