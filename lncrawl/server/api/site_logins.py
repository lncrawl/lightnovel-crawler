from fastapi import APIRouter, Body, Path, Security

from ...context import ctx
from ...dao import User
from ..models import LoginData, SiteLogin
from ..security import ensure_user

# The root router. Every login is the caller's own, and is used only for the caller's downloads.
router = APIRouter()


@router.get("s", summary="List the sites you have a login saved for")
def list_site_logins(user: User = Security(ensure_user)) -> list[SiteLogin]:
    return ctx.secrets.list_site_logins(user.id)


@router.put("/{host}", summary="Save your login of a site, in place of the one before")
def set_site_login(
    host: str = Path(description="The site, such as `example.com`"),
    body: LoginData = Body(),
    user: User = Security(ensure_user),
) -> SiteLogin:
    return ctx.secrets.set_site_login(user.id, host, body)


@router.delete("/{host}", summary="Forget your login of a site")
def delete_site_login(
    host: str = Path(description="The site, such as `example.com`"),
    user: User = Security(ensure_user),
) -> bool:
    ctx.secrets.delete_site_login(user.id, host)
    return True
