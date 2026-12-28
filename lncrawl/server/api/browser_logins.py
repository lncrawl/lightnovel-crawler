from fastapi import APIRouter, Path, Query, Request, Security

from ...context import ctx
from ...dao import User
from ..models import BrowserLogin
from ..security import ensure_admin_here, ensure_user, is_admin_here

# The root router. The window opens where the server runs, so only an admin who is there may ask.
router = APIRouter()


@router.get("s", summary="List the sites that you can sign in to with a browser")
def list_hosts(request: Request, user: User = Security(ensure_user)) -> list[str]:
    # Anybody may ask, and an empty list is how the web app knows not to offer it.
    if not is_admin_here(request, user):
        return []
    return ctx.browser_login.hosts()


@router.get(
    "",
    summary="Get the sign-in that is open, or how the last one ended",
    dependencies=[Security(ensure_admin_here)],
)
def current() -> BrowserLogin | None:
    return ctx.browser_login.current()


@router.post(
    "/done",
    summary="Say that you have signed in, so the window can close",
    dependencies=[Security(ensure_admin_here)],
)
def finish() -> BrowserLogin | None:
    return ctx.browser_login.finish()


@router.delete(
    "",
    summary="Close the window without saving a login",
    dependencies=[Security(ensure_admin_here)],
)
def cancel() -> bool:
    ctx.browser_login.cancel()
    return True


@router.post("/open/{host}", summary="Open a browser window to sign in to a site")
def start(
    host: str = Path(description="The site, such as `example.com`"),
    username: str = Query(
        default="",
        description="One of the `choices` of the site, to say what the login is for",
    ),
    user: User = Security(ensure_admin_here),
) -> BrowserLogin:
    return ctx.browser_login.start(user.id, host, username)
