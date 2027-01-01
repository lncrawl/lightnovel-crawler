from functools import cached_property
from pathlib import Path


class __AppContext__:
    @cached_property
    def config(self):
        from .config import Config

        return Config()

    @cached_property
    def activity(self):
        from .services.accounts.activity import UserActivityService

        return UserActivityService()

    @cached_property
    def admin(self):
        from .services.system.admin import AdminService

        return AdminService()

    @cached_property
    def github(self):
        from .services.sources.github import GitHubService

        return GitHubService()

    @cached_property
    def github_login(self):
        from .services.accounts.github_login import GithubLoginService

        return GithubLoginService()

    @cached_property
    def health(self):
        from .services.sources.health import SourceHealth

        return SourceHealth()

    @cached_property
    def pauses(self):
        from .services.sources.pauses import SourcePauses

        return SourcePauses()

    @cached_property
    def logger(self):
        from .services.system.logger import Logger

        return Logger()

    @cached_property
    def tasks(self):
        from .services.system.taskman import TaskService

        return TaskService()

    @cached_property
    def db(self):
        from .services.db import DB

        return DB()

    @cached_property
    def mail(self):
        from .services.system.mail import MailService

        return MailService()

    @cached_property
    def http(self):
        from .services.network.fetch import FetchService

        return FetchService()

    @cached_property
    def files(self):
        from .services.system.file import FileService

        return FileService()

    @cached_property
    def scraper(self):
        from .services.network.scraper import ScraperService

        return ScraperService()

    @cached_property
    def sources(self):
        from .services.sources import Sources

        return Sources()

    @cached_property
    def users(self):
        from .services.accounts.users import UserService

        return UserService()

    @cached_property
    def novels(self):
        from .services.content.novels import NovelService

        return NovelService()

    @cached_property
    def recommendations(self):
        from .services.content.recommendations import RecommendationService

        return RecommendationService()

    @cached_property
    def tags(self):
        from .services.content.tags import TagService

        return TagService()

    @cached_property
    def secrets(self):
        from .services.accounts.secrets import SecretService

        return SecretService()

    @cached_property
    def sponsors(self):
        from .services.accounts.sponsors import SponsorService

        return SponsorService()

    @cached_property
    def site_logins(self):
        from .services.crawling.site_logins import SiteLoginService

        return SiteLoginService()

    @cached_property
    def browser_login(self):
        from .services.crawling.browser_login import BrowserLoginService

        return BrowserLoginService()

    @cached_property
    def user_browsers(self):
        from .services.network.user_browsers import UserBrowserService

        return UserBrowserService()

    @cached_property
    def volumes(self):
        from .services.content.volumes import VolumeService

        return VolumeService()

    @cached_property
    def chapters(self):
        from .services.content.chapters import ChapterService

        return ChapterService()

    @cached_property
    def images(self):
        from .services.content.images import ChapterImageService

        return ChapterImageService()

    @cached_property
    def artifacts(self):
        from .services.content.artifacts import ArtifactService

        return ArtifactService()

    @cached_property
    def storage(self):
        from .services.system.storage import StorageService

        return StorageService()

    @cached_property
    def jobs(self):
        from .services.jobs.service import JobService

        return JobService()

    @cached_property
    def history(self):
        from .services.content.history import ReadHistoryService

        return ReadHistoryService()

    @cached_property
    def libraries(self):
        from .services.content.libraries import LibraryService

        return LibraryService()

    @cached_property
    def announcements(self):
        from .services.system.announcements import AnnouncementService

        return AnnouncementService()

    @cached_property
    def translator(self):
        from .services.content.translators import TranslationService

        return TranslationService()

    @cached_property
    def crawler(self):
        from .services.crawling.service import CrawlerService

        return CrawlerService()

    @cached_property
    def binder(self):
        from .services.binder import BinderService

        return BinderService()

    @cached_property
    def tier(self):
        from .services.accounts.access import AccessManager

        return AccessManager()

    @cached_property
    def scheduler(self):
        from .services.scheduler import JobScheduler

        return JobScheduler()

    @cached_property
    def job_notifier(self):
        from .services.notifications import JobNotificationService

        return JobNotificationService()

    @cached_property
    def updates(self):
        from .services.system.updates import UpdateService

        return UpdateService()

    # ------------------------------------------------------------
    # Context management
    # ------------------------------------------------------------

    def __init__(self) -> None:
        self.__ready = False

    def destroy(self, restarting: bool = False):
        """Close what is open. Mails that wait are still sent if it is only *restarting*."""
        self.__ready = False
        if "updates" in self.__dict__:
            self.updates.cancel()
        if "scheduler" in self.__dict__:
            self.scheduler.stop()
        if "tasks" in self.__dict__:
            self.tasks.close()
        if "sponsors" in self.__dict__:
            self.sponsors.stop()
        if "browser_login" in self.__dict__:
            self.browser_login.close()
        if "sources" in self.__dict__:
            self.sources.close()
        if "mail" in self.__dict__:
            self.mail.close(restarting)
        if "db" in self.__dict__:
            self.db.close()
        if "translator" in self.__dict__:
            self.translator.close()
        if "scraper" in self.__dict__:
            self.scraper.close()

    def setup(
        self,
        log_level: int | str | None = None,
        config_file: Path | None = None,
        sync_remote_index=True,
        wait_for_sync=True,
    ):
        if self.__ready:
            return
        self.__ready = True
        self.logger.setup(log_level)
        self.config.load(config_file)
        self.db.bootstrap()
        self.users.setup_admin()
        self.secrets.setup_secret()
        self.sources.load(sync_remote_index, wait_for_sync)

    def start(self) -> None:
        """Start the background work of a server, after `setup`."""
        self.mail.start()
        self.scheduler.start()
        self.sponsors.start()
        self.recommendations.warmup()

    def forget(self) -> None:
        """Drop every service, so that a `setup` that failed can run again.

        The settings are read anew too, as they may be what was put right in between.
        """
        self.destroy()
        for name in list(self.__dict__):
            if isinstance(getattr(type(self), name, None), cached_property):
                del self.__dict__[name]


ctx = __AppContext__()
