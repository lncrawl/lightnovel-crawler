from typing import Literal

from fastapi import APIRouter, Body, Path, Query

from ...context import ctx
from ...dao import Job
from ...utils.proxy_tools import ProxyExit
from ..models import (
    CleanupKey,
    ConfigSection,
    ConfigUpdateRequest,
    JobBulkRequest,
    JobPriorityRequest,
    ProxyItem,
    ProxyTest,
    QueueStatus,
    SourceFailure,
    SourceHealthItem,
    SourceRelease,
    StorageCleanup,
    StorageOverview,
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
def update() -> SourceRelease:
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


@router.post("/proxies/test", summary="Send a request through a proxy, saved or not")
def test_proxy(body: ProxyExit = Body()) -> ProxyTest:
    return ProxyTest(**ctx.scraper.test_proxy(body))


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


@router.post("/runner/pause", summary="Let the runners finish what they hold and take nothing new")
def pause() -> bool:
    ctx.scheduler.pause()
    return True


@router.post("/runner/resume", summary="Let the runners take jobs again")
def resume() -> bool:
    ctx.scheduler.resume()
    return True


@router.get("/queue", summary="What waits and what failed lately, by user, source and type")
def queue(
    hours: int = Query(default=24, ge=1, le=24 * 14, description="How far back a failure counts"),
) -> QueueStatus:
    return ctx.jobs.summary(hours)


@router.post(
    "/jobs/cancel",
    summary="Cancel the unfinished requests that match. Returns how many, at most 500 at a time",
)
def cancel_jobs(body: JobBulkRequest = Body()) -> int:
    return ctx.jobs.cancel_many(
        user_id=body.user_id,
        domain=body.domain,
        job_type=body.type,
    )


@router.post(
    "/jobs/retry-failed",
    summary="Make the requests that failed lately again. Returns how many, at most 500 at a time",
)
def retry_failed_jobs(
    body: JobBulkRequest = Body(),
    hours: int = Query(default=24, ge=1, le=24 * 14, description="How far back a failure counts"),
) -> int:
    return ctx.jobs.retry_failed(
        user_id=body.user_id,
        domain=body.domain,
        job_type=body.type,
        hours=hours,
    )


@router.put("/job/{job_id}/priority", summary="Give a request and everything under it a priority")
def set_job_priority(
    job_id: str = Path(),
    body: JobPriorityRequest = Body(),
) -> Job:
    return ctx.jobs.set_priority(job_id, body.priority)


@router.post(
    "/jobs/delete",
    summary="Delete the finished requests that match. Returns how many, at most 500 at a time",
)
def delete_jobs(body: JobBulkRequest = Body()) -> int:
    return ctx.jobs.delete_many(
        user_id=body.user_id,
        domain=body.domain,
        job_type=body.type,
        status=body.status,
    )


@router.get("/source-health", summary="How the jobs of each source ended lately, the worst first")
def source_health(
    days: int = Query(default=7, ge=1, le=14, description="How far back a job counts"),
) -> list[SourceHealthItem]:
    return ctx.jobs.source_health(days)


@router.get("/source-health/{domain}/errors", summary="The most common errors of a source")
def source_errors(
    domain: str = Path(),
    days: int = Query(default=7, ge=1, le=14, description="How far back a job counts"),
) -> list[SourceFailure]:
    return ctx.jobs.source_errors(domain, days)


@router.get("/storage", summary="Disk use, and the last measurement of the novel folders")
def storage() -> StorageOverview:
    return ctx.storage.overview()


@router.post("/storage/measure", summary="Start to measure the novel folders, in the background")
def measure_storage() -> bool:
    return ctx.storage.measure()


@router.post("/storage/measure/stop", summary="Stop the measurement, and keep the last one")
def stop_measure_storage() -> bool:
    return ctx.storage.stop_measure()


@router.get("/storage/cleanup", summary="What the cleanup does, and how much it would take now")
def list_cleanup() -> list[StorageCleanup]:
    return ctx.storage.cleanup()


@router.post("/storage/scrub", summary="Start the cleanup, or one task of it, in the background")
def scrub_storage(
    task: CleanupKey | None = Query(default=None, description="Only this task, all when left out"),
) -> bool:
    return ctx.storage.scrub(task)


@router.delete(
    "/storage/novel/{novel_id}/artifacts",
    summary="Delete the e-book files of a novel. Returns how many",
)
def delete_novel_artifacts(novel_id: str = Path()) -> int:
    return ctx.storage.delete_artifacts(novel_id)


@router.delete(
    "/storage/novel/{novel_id}/images",
    summary="Delete the picture files of a novel, which can be fetched again. Returns how many",
)
def delete_novel_images(novel_id: str = Path()) -> int:
    return ctx.storage.delete_images(novel_id)


@router.delete("/storage/folder/{name}", summary="Delete a novel folder that belongs to no novel")
def delete_stray_folder(name: str = Path()) -> bool:
    ctx.storage.delete_folder(name)
    return True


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
