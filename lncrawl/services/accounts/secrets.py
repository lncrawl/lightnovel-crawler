import logging
from secrets import token_bytes
from typing import Any

from cryptography.fernet import Fernet
import sqlmodel as sq

from ...context import ctx
from ...dao import Secret, User, UserRole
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
            # The admin can be another one now, and whoever had them may be deleted
            secret.user_id = token_key.user_id = admin.id
            sess.commit()
            self._secret_key = secret.value
            self._token_key = token_key.value
        ctx.site_logins.adopt_shared(admin.id)

    def hand_over(self, sess: sq.Session, user_id: str) -> None:
        """Give the keys of the server to another administrator, as *user_id* is about to go.

        They would be deleted along, and nothing encrypted or signed with them could be read again.
        """
        heir = sess.exec(
            sq.select(User.id)
            .where(
                User.role == UserRole.ADMIN,
                User.id != user_id,
            )
            .order_by(
                sq.col(User.is_active).desc(),
                sq.col(User.created_at),
            )
            .limit(1)
        ).first()
        if heir:
            sess.exec(
                sq.update(Secret)
                .where(
                    sq.col(Secret.user_id) == user_id,
                    sq.col(Secret.name).in_(_SERVER_KEYS),
                )
                .values(user_id=heir)
            )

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
            stmt = sq.select(Secret)
            cnt = sq.select(sq.func.count()).select_from(Secret)

            # Apply filter
            conditions: list[Any] = []
            conditions.append(Secret.user_id == user_id)
            conditions.append(sq.col(Secret.name).not_in(_SERVER_KEYS))
            if search:
                conditions.append(sq.col(Secret.name).ilike(f"%{search}%"))

            if conditions:
                cnd = sq.and_(*conditions)
                stmt = stmt.where(cnd)
                cnt = cnt.where(cnd)

            # Apply sorting
            stmt = stmt.order_by(sq.col(Secret.created_at).desc())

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
