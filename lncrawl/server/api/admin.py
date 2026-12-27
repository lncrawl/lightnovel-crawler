from typing import Literal

from fastapi import APIRouter, Body, Path, Query

from ...context import ctx
from ...utils.proxy_tools import ProxyExit
from ..models import (
    ConfigSection,
    ConfigUpdateRequest,
    LoginData,
    ProxyItem,
    SiteLogin,
)
from ..models.activity import (
    DailyActiveUsers,
    DailyTypeCount,
    EngagementBucket,
    GlobalActivitySummary,
    HourlyActivityCell,
    TopNovelActivity,
    TopUserActivity,
)

# The root router
router = APIRouter()


@router.post("/update-sources", summary="Update sources from the repository")
def update() -> int:
    # Not `async`: it takes seconds, and nothing else would be answered meanwhile.
    return ctx.admin.update_sources()


@router.post("/soft-restart", summary="Reload application context and restart the scheduler")
def soft_restart() -> None:
    ctx.admin.soft_restart()


@router.get("/runner/status", summary="Get runner status")
def status() -> bool:
    return bool(ctx.scheduler.running)


@router.get("/proxies", summary="List configured proxies and what each is doing")
def list_proxies() -> list[ProxyItem]:
    return [ProxyItem(**item) for item in ctx.scraper.proxies()]


@router.put("/proxies", summary="Replace the configured proxies")
def set_proxies(body: list[ProxyExit] = Body()) -> list[ProxyItem]:
    return [ProxyItem(**item) for item in ctx.scraper.set_proxies(body)]


@router.get("/site-logins", summary="List the sites that have a login saved")
def list_site_logins() -> list[SiteLogin]:
    return ctx.secrets.list_site_logins()


@router.put("/site-login/{host}", summary="Save the login of a site, in place of any other")
def set_site_login(
    host: str = Path(description="The site, such as `example.com`"),
    body: LoginData = Body(),
) -> SiteLogin:
    return ctx.secrets.set_site_login(host, body)


@router.delete("/site-login/{host}", summary="Forget the login of a site")
def delete_site_login(host: str = Path()) -> bool:
    ctx.secrets.delete_site_login(host)
    return True


@router.post("/runner/start", summary="Start the runner")
def start() -> bool:
    ctx.scheduler.start()
    return True


@router.post("/runner/stop", summary="Stops the runner")
def stop() -> bool:
    ctx.scheduler.stop()
    return True


@router.get(
    "/configs",
    summary="List application configs",
)
def list_configs() -> list[ConfigSection]:
    return ctx.admin.config_sections()


@router.patch(
    "/configs",
    summary="Update application configs",
)
def patch_configs(
    body: list[ConfigUpdateRequest] = Body(...),
) -> None:
    ctx.admin.update_config(body)


ActivityDataType = Literal[
    "summary",
    "dau",
    "type-trend",
    "top-users",
    "top-novels",
    "engagement",
    "hourly-heatmap",
]


@router.get("/activity", summary="Get admin activity dashboard data", response_model=None)
def get_activity_data(
    type: ActivityDataType = Query(..., description="Which dataset to return"),
    days: int = Query(default=30, ge=1, le=365),
    limit: int = Query(default=20, ge=1, le=100),  # only used when type="top-users"
    tz_offset: int = Query(
        default=0,
        ge=-720,
        le=840,
        description="Minutes to add to UTC for hourly-heatmap bucketing (= -Date.getTimezoneOffset())",
    ),
) -> (
    GlobalActivitySummary
    | list[DailyActiveUsers]
    | list[DailyTypeCount]
    | list[TopUserActivity]
    | list[TopNovelActivity]
    | list[EngagementBucket]
    | list[HourlyActivityCell]
):
    if type == "summary":
        return ctx.activity.get_admin_summary(days)
    elif type == "dau":
        return ctx.activity.get_admin_dau(days)
    elif type == "type-trend":
        return ctx.activity.get_admin_type_trend(days)
    elif type == "top-novels":
        return ctx.activity.get_admin_top_novels(days, limit)
    elif type == "engagement":
        return ctx.activity.get_admin_engagement(days)
    elif type == "hourly-heatmap":
        return ctx.activity.get_admin_hourly_heatmap(days, tz_offset)
    else:
        return ctx.activity.get_admin_top_users(days, limit)
