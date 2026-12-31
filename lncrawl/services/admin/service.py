from ...context import ctx
from ...core.diagnosis import explain
from ...exceptions import ScraperErrorGroup, ServerErrors
from ...server.models import ConfigUpdateRequest, SourceRelease
from .config import list_config_sections, update_config


class AdminService:
    def soft_restart(self):
        ctx.destroy()
        ctx.setup(wait_for_sync=False)
        ctx.sources.ensure_load()
        ctx.scheduler.start()
        ctx.mail.start()

    def config_sections(self):
        return list_config_sections()

    def update_config(self, body: list[ConfigUpdateRequest]):
        for change in body:
            update_config(change.section, change.key, change.value, dry_run=True)
        for change in body:
            update_config(change.section, change.key, change.value)
        list_config_sections.cache_clear()

        # The exits, the solver and the patience settings are read once, when the shared
        # scraper state is built, so without this a crawler setting applies only after a
        # restart while the settings page reports it as live.
        if any(change.section == "crawler" for change in body):
            ctx.scraper.invalidate()

    def update_sources(self) -> SourceRelease:
        try:
            ctx.sources.refresh()
        except (ValueError, *ScraperErrorGroup) as e:
            raise ServerErrors.source_not_updated.with_extra(explain(e) or e) from e
        return ctx.sources.release
