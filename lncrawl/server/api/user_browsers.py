from fastapi import APIRouter, Body, Path, Request, Security

from ...context import ctx
from ...dao import User
from ..models import BrowserNews, BrowserPage, BrowserSites
from ..security import ensure_user

# The root router. A browser works only for the user who is signed in there.
router = APIRouter()


@router.post("/next", summary="Wait for a page that your browser should open for your downloads")
async def next_errand(
    request: Request,
    body: BrowserSites = Body(),
    user: User = Security(ensure_user),
) -> BrowserNews:
    return await ctx.user_browsers.next_errand(
        user.id,
        body.sites,
        request.is_disconnected,
    )


@router.post("/page/{errand_id}", summary="Hand over a page that your browser opened")
def deliver(
    errand_id: str = Path(),
    body: BrowserPage = Body(),
    user: User = Security(ensure_user),
) -> None:
    ctx.user_browsers.deliver(user.id, errand_id, body)
