from fastapi import APIRouter, Body, Path, Query, Request, Security

from ...context import ctx
from ...dao import User
from ..models import LoginData, LoginSite, LoginTest
from ..security import ensure_user, is_admin_here

# The root router. Every login is the caller's own, and is used only for the caller's downloads.
router = APIRouter()

_host = Path(description="The site, such as `example.com`")
_username = Query(description="The username of one of your logins of this site")


@router.get("s", summary="List the sites that can use a login, with yours")
def list_sites(user: User = Security(ensure_user)) -> list[LoginSite]:
    return ctx.site_logins.sites(user.id)


@router.put("/{host}", summary="Save a login of a site, in place of yours with this username")
def save(
    host: str = _host,
    body: LoginData = Body(),
    user: User = Security(ensure_user),
) -> LoginSite:
    return ctx.site_logins.save(user.id, host, body)


@router.post("/{host}/signed-in", summary="Save the login that you just signed in with")
def signed_in(
    host: str = _host,
    body: LoginData = Body(description="With a username only where the site has `choices`"),
    user: User = Security(ensure_user),
) -> LoginSite:
    return ctx.site_logins.signed_in(user.id, host, body)


@router.post("/{host}/use", summary="Use this one of your logins of a site")
def use(
    host: str = _host,
    username: str = _username,
    user: User = Security(ensure_user),
) -> LoginSite:
    return ctx.site_logins.use(user.id, host, username)


@router.post("/{host}/test", summary="Ask the site whether it takes one of your logins")
def test(
    request: Request,
    host: str = _host,
    username: str = _username,
    window: bool = Query(
        default=False,
        description="Open a browser window if the site first checks that you are a person",
    ),
    user: User = Security(ensure_user),
) -> LoginTest:
    # A window opens on the machine this runs on, so only for somebody who is there.
    here = is_admin_here(request, user)
    return ctx.site_logins.test(user.id, host, username, here, window)


@router.delete("/{host}/test", summary="Stop testing one of your logins")
def stop_test(
    host: str = _host,
    username: str = _username,
    user: User = Security(ensure_user),
) -> None:
    ctx.site_logins.stop_test(user.id, host, username)


@router.delete("/{host}", summary="Forget one of your logins of a site")
def forget(
    host: str = _host,
    username: str = _username,
    user: User = Security(ensure_user),
) -> LoginSite:
    return ctx.site_logins.forget(user.id, host, username)
