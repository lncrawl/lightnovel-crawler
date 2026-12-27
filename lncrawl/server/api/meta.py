from fastapi import APIRouter, Query, Security
from fastapi.responses import JSONResponse
from pydantic import HttpUrl
from starlette.responses import FileResponse

from ...assets.images import favicon_icon
from ...context import ctx
from ..models import SourceItem
from ..security import ensure_static_user, ensure_user

# The root router
router = APIRouter()


@router.get(
    "/supported-sources",
    summary="Returns a list of supported sources",
    dependencies=[Security(ensure_user)],
    response_model=list[SourceItem],
)
def list_supported_sources():
    result = ctx.sources.list(include_rejected=True)
    return JSONResponse(
        content=[item.model_dump() for item in result],
        headers={
            "ETag": ctx.sources.etag,
            "Cache-Control": "public, max-age=14400",
        },
    )


@router.get(
    "/favicon",
    summary="Get favicon of a site",
    dependencies=[Security(ensure_static_user)],
)
def get_favicon(
    url: HttpUrl = Query(description="URL"),
) -> FileResponse:
    file = ctx.http.favicon(str(url))
    return FileResponse(
        file,
        filename="favicon.ico",
        media_type="image/x-icon",
        headers={
            "Cache-Control": "public, max-age=31536000, immutable"
            if file != favicon_icon()
            else "public, max-age=3600",
            "X-Content-Type-Options": "nosniff",
        },
    )
