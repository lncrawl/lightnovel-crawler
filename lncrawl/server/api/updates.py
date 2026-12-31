from fastapi import APIRouter

from ...context import ctx
from ..models import AppUpdate

# The root router
router = APIRouter()


@router.get("", summary="Get the newer version of the desktop app, if there is one")
def get_update() -> AppUpdate | None:
    return ctx.updates.info()


@router.post("/install", summary="Download the new version and start its installer")
def install_update() -> AppUpdate | None:
    return ctx.updates.install()


@router.delete("/install", summary="Stop the download of the new version")
def cancel_update() -> bool:
    ctx.updates.cancel()
    return True
