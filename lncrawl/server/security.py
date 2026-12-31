from ipaddress import IPv4Address, IPv6Address, ip_address, ip_network
from urllib.parse import urlsplit

from fastapi import Query, Request, Response, Security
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


def client_address(request: Request) -> str | None:
    """The address on the internet that a request came from, to count what it does wrong.

    A proxy in front of the server connects for everybody, so by its address one guesser
    would lock all users out. It is on this machine or network, and adds whom it speaks for
    at the end of `X-Forwarded-For`. What is before that the client wrote itself, and so is
    all of it when the client connects directly: the first address on the internet, seen
    from here, is the one to trust.

    None if there is no such address: on a home network, or behind a proxy that does not
    send the header.
    """
    forwarded = ",".join(request.headers.getlist("x-forwarded-for")).split(",")
    for host in (request.client.host if request.client else "", *reversed(forwarded)):
        address = _address(host.strip())
        if address is None:
            return None
        if address.is_global:
            if address.version == 4:
                return str(address)
            # A customer gets a whole /64 of IPv6, so a guesser has no end of addresses there
            return str(ip_network((address, 64), strict=False))
    return None


def authenticate(
    request: Request,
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
        user = ctx.users.verify(login, client_address(request))
    elif bearer:
        user = ctx.users.verify_token(bearer.credentials, scopes)
    else:
        raise ServerErrors.unauthorized
    if not user.is_active:
        raise ServerErrors.inactive_user
    return user


def ensure_user(
    request: Request,
    security_scopes: SecurityScopes,
    basic: HTTPBasicCredentials | None = Security(basic_auth),
    bearer: HTTPAuthorizationCredentials | None = Security(bearer_auth),
) -> User:
    return authenticate(request, basic, bearer, security_scopes.scopes)


def ensure_static_user(
    request: Request,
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
        return authenticate(request, basic, bearer, [])
    user = ctx.users.verify_url_token(token, URL_TOKEN_STATIC)
    if not user.is_active:
        raise ServerErrors.inactive_user
    return user


def keep_signed_in(response: Response, bearer: HTTPAuthorizationCredentials | None) -> None:
    """Give the session that has just changed its own password a login to go on with.

    The change ends every login made before it, and the one of this request is among
    them. The new one goes where the web app looks for a renewed login. A caller that
    signed in with its password, and not a token, has nothing to renew.
    """
    if bearer is None:
        return
    renewed = ctx.users.renew_after_password_change(bearer.credentials)
    if renewed:
        response.headers["X-Refresh-Token"] = renewed


def ensure_admin(user: User = Security(ensure_user)) -> User:
    # Not by a scope of the token: that is the role at sign-in, so a user who was made
    # an administrator since then would be refused until the token is renewed.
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
_FORWARDED = (
    "forwarded",
    "x-forwarded-for",
    "x-forwarded-host",
    "x-real-ip",
    "via",
)


def is_at_this_machine(request: Request) -> bool:
    """Whether the request was made by a browser on the machine this server runs on.

    It can use the machine's address on the network instead of `localhost`. Such a connection
    has the same address at both ends.

    A proxy on this machine connects from it too, for whoever is behind it. Most say so in a
    header, and one that does not still passes on the address of the page that asked. So a page
    has to be at `localhost`, which nobody else can open, or be this server's own.
    """
    client = _address(request.client.host if request.client else "")
    host, port = request.scope.get("server") or ("", None)
    server = _address(host)
    if client is None or not (client.is_loopback or client == server):
        return False
    if any(name in request.headers for name in _FORWARDED):
        return False
    pages = [f"{request.url.scheme}://{request.headers.get('host', '')}"]
    pages += [request.headers[name] for name in ("origin", "referer") if name in request.headers]
    return all(_is_local_page(page, server, port) for page in pages)


def is_admin_here(request: Request, user: User) -> bool:
    """Whether *user* is an administrator at the machine itself, for what opens a window on it."""
    return user.role == UserRole.ADMIN and is_at_this_machine(request)


def ensure_admin_here(request: Request, user: User = Security(ensure_admin)) -> User:
    if not is_admin_here(request, user):
        raise ServerErrors.forbidden
    return user


def _address(host: str) -> IPv4Address | IPv6Address | None:
    try:
        address = ip_address(host)
    except ValueError:
        return None
    return getattr(address, "ipv4_mapped", None) or address


def _is_local_page(
    url: str,
    server: IPv4Address | IPv6Address | None,
    port: int | None,
) -> bool:
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
        used = parts.port or (443 if parts.scheme == "https" else 80)
    except ValueError:
        return False
    if host == "localhost":
        return True
    address = _address(host)
    if address is None:
        return False
    return address.is_loopback or (address == server and used == port)
