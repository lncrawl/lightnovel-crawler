import sqlmodel as sa

from ..enums import UserRole, UserTier
from ..utils.crypto_tools import generate_token
from ._base import BaseTable
from ._enum import IntEnumType


class User(BaseTable, table=True):
    __tablename__ = "users"  # type: ignore

    referrer_id: str | None = sa.Field(
        default=None,
        foreign_key="users.id",
        ondelete="SET NULL",
        nullable=True,
    )

    password: str = sa.Field(description="Hashed password", exclude=True)
    email: str = sa.Field(unique=True, index=True, description="User Email")
    name: str | None = sa.Field(default=None, description="Full name")
    role: UserRole = sa.Field(
        default=UserRole.USER,
        sa_column=sa.Column(sa.Enum(UserRole, native_enum=False), nullable=False),
        description="User role",
    )
    tier: UserTier = sa.Field(
        default=UserTier.BASIC,
        sa_column=sa.Column(IntEnumType(UserTier), nullable=False),
        description="User tier",
    )
    is_active: bool = sa.Field(default=True, description="Active status")
    is_verified: bool = sa.Field(
        default=False,
        sa_column_kwargs={"server_default": sa.false()},
        description="Email verification status",
    )

    @property
    def is_admin(self):
        return self.role == UserRole.ADMIN


class UserToken(sa.SQLModel, table=True):
    __tablename__ = "user_tokens"  # type: ignore

    token: str = sa.Field(
        default_factory=generate_token,
        sa_column=sa.Column(sa.CHAR(10), primary_key=True, nullable=False),
    )
    user_id: str = sa.Field(foreign_key="users.id", ondelete="CASCADE")
    expires_at: int = sa.Field(sa_type=sa.BigInteger, nullable=False)
