from ipaddress import ip_address
from urllib.parse import urlsplit

from fastapi import Query, Request, Security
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
from ..services.users import URL_TOKEN_STATIC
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


def ensure_static_user(
    token: str | None = Query(
        default=None,
        description="The `static` token of `POST /api/auth/me/url-token/static`",
    ),
    basic: HTTPBasicCredentials | None = Security(basic_auth),
    bearer: HTTPAuthorizationCredentials | None = Security(bearer_auth),
) -> User:
    """For a route that an `<img>` loads, which cannot send a header: the user of the
    `static` token in `?token=`, or else of the headers `ensure_user` reads.

    The login token is never taken from the address, where logs and history keep it.
    The `static` token carries no scopes, so a route that needs one cannot use this.
    """
    if token is None:
        return authenticate(basic, bearer, [])
    user = ctx.users.verify_url_token(token, URL_TOKEN_STATIC)
    if not user.is_active:
        raise ServerErrors.inactive_user
    return user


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


# What a proxy adds to say whom it speaks for.
_FORWARDED = ("forwarded", "x-forwarded-for", "x-forwarded-host", "x-real-ip", "via")


def is_at_this_machine(request: Request) -> bool:
    """Whether the request was made by a browser on the machine this server runs on.

    A proxy on this machine connects from it too, for whoever is behind it. Most say so in a
    header, and one that does not still passes on the address of the page that asked.
    """
    if not request.client or not _is_loopback(request.client.host):
        return False
    if any(name in request.headers for name in _FORWARDED):
        return False
    pages = [f"//{request.headers.get('host', '')}"]
    pages += [request.headers[name] for name in ("origin", "referer") if name in request.headers]
    return all(_is_loopback(_hostname(page)) for page in pages)


def ensure_admin_here(request: Request, user: User = Security(ensure_admin)) -> User:
    """An administrator at the machine itself, for what opens a window on it."""
    if not is_at_this_machine(request):
        raise ServerErrors.forbidden
    return user


def _hostname(url: str) -> str:
    try:
        return urlsplit(url).hostname or ""
    except ValueError:
        return ""


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ip_address(host).is_loopback
    except ValueError:
        return False
