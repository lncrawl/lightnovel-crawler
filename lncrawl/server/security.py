from fastapi import Security
from fastapi.security import (
    HTTPAuthorizationCredentials,
    HTTPBasic,
    HTTPBasicCredentials,
    HTTPBearer,
    SecurityScopes,
)

from ..context import ctx
from ..dao.user import User, UserRole
from ..exceptions import ServerErrors
from .models import LoginRequest

basic_auth = HTTPBasic(auto_error=False)
bearer_auth = HTTPBearer(auto_error=False)


def authenticate(
    basic: HTTPBasicCredentials | None,
    bearer: HTTPAuthorizationCredentials | None,
    scopes: list[str],
) -> User:
    """Resolve a user from parsed Basic/Bearer credentials. Raises ServerErrors
    on missing credentials or an inactive user; usable outside FastAPI's DI."""
    if basic:
        login = LoginRequest(
            email=basic.username,
            password=basic.password,
        )
        user = ctx.users.verify(login)
    elif bearer:
        user = ctx.users.verify_token(bearer.credentials, scopes)
    else:
        raise ServerErrors.unauthorized
    if not user.is_active:
        raise ServerErrors.inactive_user
    return user


def ensure_user(
    security_scopes: SecurityScopes,
    basic: HTTPBasicCredentials | None = Security(basic_auth),
    bearer: HTTPAuthorizationCredentials | None = Security(bearer_auth),
) -> User:
    return authenticate(basic, bearer, security_scopes.scopes)


def ensure_admin(
    user: User = Security(ensure_user, scopes=[UserRole.ADMIN]),
) -> User:
    if user.role != UserRole.ADMIN:
        raise ServerErrors.forbidden
    return user


def ensure_local(
    user: User = Security(ensure_user, scopes=[UserRole.LOCAL]),
) -> User:
    # LOCAL scope is granted during token creation for local requests, but the
    # underlying user must have ADMIN role to access local-only endpoints.
    if user.role != UserRole.ADMIN:
        raise ServerErrors.forbidden
    return user
