from fastapi import APIRouter

from ...utils.platforms import open_link
from ..models import OpenLinkRequest

# The root router
router = APIRouter()


@router.post("", summary="Open a link in the default browser of this machine")
def open_app_link(body: OpenLinkRequest) -> bool:
    """The window of the desktop app is a browser without the logins of its user."""
    return open_link(str(body.url))
