import re
from typing import Any

import sqlmodel as sq

from ...context import ctx
from ...dao import Job, JobStatus, JobType, User
from ...server.models import QueueGroup, QueueStatus, SourceFailure, SourceHealthItem
from ...utils.time_utils import current_timestamp
from .queries import failed_lately

# With fewer finished jobs, the share that failed says little about a source.
_ENOUGH_JOBS = 5

# Different texts of errors that are read to find the common ones of a source. Many, because one
# with an address in it has another text in each job.
_ERROR_TEXTS = 10_000

_ADDRESS = re.compile(r"https?://[^\s'\"<>)\]]+")


class JobOverview:
    """What the pages of an administrator show about all jobs."""

    def summary(self, hours: int = 24, limit: int = 20) -> QueueStatus:
        """What waits and what failed lately, as a whole and by user, source and type."""
        is_request = sq.col(Job.parent_job_id).is_(None)
        is_open = sq.col(Job.is_done).is_(False)
        has_failed = sq.and_(*failed_lately(hours))

        def count(condition: Any) -> Any:
            return sq.func.coalesce(sq.func.sum(sq.case((condition, 1), else_=0)), 0)

        opened, failed = count(is_open), count(has_failed)

        def groups(column: Any) -> list[tuple[Any, int, int]]:
            rows = sess.exec(
                sq.select(column, opened, failed)
                .where(is_request, sq.or_(is_open, has_failed), sq.col(column).is_not(None))
                .group_by(column)
                .order_by(sq.desc(opened), sq.desc(failed))
                .limit(limit)
            ).all()
            return [(key, int(a), int(b)) for key, a, b in rows]

        with ctx.db.session() as sess:
            pending, active, total_failed = sess.exec(
                sq.select(
                    count(sq.and_(is_open, Job.status == JobStatus.PENDING)),
                    count(sq.and_(is_open, Job.status != JobStatus.PENDING)),
                    failed,
                ).where(is_request, sq.or_(is_open, has_failed))
            ).one()
            by_user = groups(Job.user_id)
            by_domain = groups(Job.domain)
            by_type = groups(Job.type)
            users = sess.exec(
                sq.select(User.id, User.name, User.email).where(
                    sq.col(User.id).in_([key for key, _, _ in by_user])
                )
            ).all()

        names = {id: (name or email, email) for id, name, email in users}
        return QueueStatus(
            running=ctx.scheduler.running,
            paused=ctx.scheduler.paused,
            held=ctx.scheduler.held,
            pending=int(pending),
            active=int(active),
            failed=int(total_failed),
            hours=hours,
            by_user=[
                QueueGroup(
                    key=key,
                    label=names.get(key, (key, None))[0],
                    detail=names.get(key, (key, None))[1],
                    open=a,
                    failed=b,
                )
                for key, a, b in by_user
            ],
            by_domain=[QueueGroup(key=key, label=key, open=a, failed=b) for key, a, b in by_domain],
            by_type=[
                QueueGroup(
                    key=str(int(key)),
                    label=JobType(key).name.replace("_", " ").title(),
                    open=a,
                    failed=b,
                )
                for key, a, b in by_type
            ],
        )

    def source_health(
        self,
        days: int = 7,
        domain: str | None = None,
    ) -> list[SourceHealthItem]:
        """How the jobs of each source ended in the last *days*, the worst first.

        A source with few jobs comes after the others, so that a single failure is not at the top.
        One that is turned off here is always listed, or it could not be turned on again.
        With a *domain*, only that one is, whether it has any jobs or not.
        """
        ctx.sources.ensure_load()
        wanted = sq.col(Job.domain).is_not(None) if domain is None else Job.domain == domain

        with ctx.db.session() as sess:
            rows = sess.exec(
                sq.select(
                    Job.domain,
                    Job.status,
                    sq.func.count(),
                    sq.func.max(Job.finished_at),
                )
                .where(wanted, *self._tried_since(days))
                .group_by(sq.col(Job.domain), sq.col(Job.status))
            ).all()

        tally = ctx.health.tally()
        items: dict[str, SourceHealthItem] = {}
        if domain is not None:
            items[domain] = SourceHealthItem(domain=domain)
        for host, status, count, last_at in rows:
            if not host:
                continue
            item = items.setdefault(host, SourceHealthItem(domain=host))
            if status == JobStatus.SUCCESS:
                item.success = count
            elif status == JobStatus.FAILED:
                item.failed = count
                item.last_failed_at = last_at
        for source in ctx.sources.list(include_rejected=True):
            if source.disabled_here and domain is None:
                items.setdefault(source.domain, SourceHealthItem(domain=source.domain))
            item = items.get(source.domain)
            if item is not None:
                item.is_known = True
                item.is_local = source.is_local
                item.is_disabled = source.is_disabled
                item.disabled_here = source.disabled_here
                item.disable_reason = source.disable_reason
        for item in items.values():
            item.reasons = tally.get(item.domain, {})
            left = ctx.pauses.left(item.domain)
            if left:
                item.paused_until = current_timestamp() + round(left * 1000)

        def badness(item: SourceHealthItem) -> tuple[bool, float, int]:
            total = item.success + item.failed
            return total >= _ENOUGH_JOBS, item.failed / total if total else 0, item.failed

        by_name = sorted(items.values(), key=lambda item: item.domain)
        return sorted(by_name, key=badness, reverse=True)

    def source_errors(
        self,
        domain: str,
        days: int = 7,
        limit: int = 10,
    ) -> list[SourceFailure]:
        """The most common errors of *domain* in the last *days*.

        The address differs in each job, so errors that differ in nothing else count as one.
        """
        amount = sq.func.count()
        with ctx.db.session() as sess:
            rows = sess.exec(
                sq.select(
                    Job.error,
                    amount,
                    sq.func.max(Job.finished_at),
                    sq.func.max(Job.id),
                )
                .where(
                    Job.domain == domain,
                    Job.status == JobStatus.FAILED,
                    *self._tried_since(days),
                )
                .group_by(sq.col(Job.error))
                .order_by(sq.desc(amount))
                .limit(_ERROR_TEXTS)
            ).all()

        found: dict[str, SourceFailure] = {}
        for error, count, finished_at, job_id in rows:
            last_at = finished_at or 0
            message = _ADDRESS.sub("(address)", error or "").strip() or "No error was recorded"
            known = found.get(message)
            if known is None:
                found[message] = SourceFailure(
                    message=message, count=count, last_at=last_at, job_id=job_id
                )
                continue
            known.count += count
            if last_at > known.last_at:
                known.last_at, known.job_id = last_at, job_id
        return sorted(found.values(), key=lambda item: item.count, reverse=True)[:limit]

    def _tried_since(self, days: int) -> tuple[Any, ...]:
        """The jobs of the last *days* whose end says something about their source.

        Most canceled ones never started. A search of all sources asks each of them, wanted or
        not, and one that finds nothing still succeeds.
        """
        since = current_timestamp() - days * 24 * 60 * 60 * 1000
        return (
            sq.col(Job.status).in_([JobStatus.SUCCESS, JobStatus.FAILED]),
            sq.col(Job.finished_at) >= since,
            sq.or_(Job.type != JobType.SEARCH_SOURCE, sq.col(Job.parent_job_id).is_(None)),
        )
