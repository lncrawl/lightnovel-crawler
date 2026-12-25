#!/usr/bin/env python3
"""
Build lightnovel-crawler source index to use for update checking.
"""

from datetime import datetime, timezone
import gzip
from html import escape
import json
import logging
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event
import time
from typing import Any
from urllib.parse import quote_plus, unquote_plus

import httpx
from scraper import extract_host

try:
    path = os.path.realpath(os.path.abspath(__file__))
    sys.path.insert(0, os.path.dirname(os.path.dirname(path)))
    from lncrawl.assets.languages import language_codes
    from lncrawl.context import ctx
    from lncrawl.core import TaskManager
    from lncrawl.server.models import CrawlerInfo
    from lncrawl.services.sources.helper import batch_import, create_crawler_info
    from lncrawl.services.sources.spec_sync import PUBLISHED, load_disabled, unpack_specs
    from lncrawl.services.sources.spec_tier import load_specs
except ImportError:
    raise

logger = logging.getLogger()

# =========================================================================================== #
# Configurations
# =========================================================================================== #

WORKDIR = Path(__file__).parent.parent.absolute()

SOURCES_FOLDER = WORKDIR / "sources"
INDEX_FILE = SOURCES_FOLDER / "_index.json"
INDEX_ZIP_FILE = SOURCES_FOLDER / "_index.zip"
CONTRIB_CACHE_FILE = WORKDIR / ".github" / "contribs.json"

README_FILE = WORKDIR / "README.md"
SOURCES_DOC_FILE = WORKDIR / "SOURCES.md"
SUPPORTED_SOURCE_LIST_QUE = "<!-- auto generated supported sources list -->"
REJECTED_SOURCE_LIST_QUE = "<!-- auto generated rejected sources list -->"
SOURCE_COUNT_QUE = "<!-- auto generated source count -->"
HELP_RESULT_QUE = "<!-- auto generated command line output -->"

REPO_OWNER = "lncrawl"
REPO_NAME = "lightnovel-crawler"
REPO_URL = f"https://github.com/{REPO_OWNER}/{REPO_NAME}"
FILE_DOWNLOAD_URL = f"https://raw.githubusercontent.com/{REPO_OWNER}/{REPO_NAME}"
DEFINITIONS_URL = f"https://github.com/{REPO_OWNER}/sources/blob/main/specs"
WHEEL_RELEASE_URL = f"{REPO_URL}/releases/download/v%s/lightnovel_crawler-%s-py3-none-any.whl"

# =========================================================================================== #
# The index data
# =========================================================================================== #

session = httpx.Client(
    http2=True,
    verify=False,
    follow_redirects=True,
)

INDEX_DATA: dict[str, Any] = {
    "v": int(time.time()),
    "app": {
        "windows": "https://go.bitanon.dev/lncrawl-windows",
        "linux": "https://go.bitanon.dev/lncrawl-linux",
    },
    "rejected": {},
    "supported": {},
    "crawlers": {},
}

try:
    logger.info("Getting latest app version")
    resp = session.get("https://pypi.org/pypi/lightnovel-crawler/json")
    resp.raise_for_status()
    pypi_data = resp.json()
    info = pypi_data["info"]
    logger.info(f"Latest version: {info['version']}")

    INDEX_DATA["app"]["version"] = info["version"]
    INDEX_DATA["app"]["home"] = info["home_page"]
    INDEX_DATA["app"]["pypi"] = info["release_url"]
except Exception:
    logger.error("Failed to get latest app data", exc_info=True)
    exit(1)

# =========================================================================================== #
# Generate sources index
# =========================================================================================== #

assert SOURCES_FOLDER.is_dir()

# Current git branch
try:
    commit_hash = subprocess.check_output(["git", "rev-parse", "HEAD"])
    REPO_BRANCH = commit_hash.decode("utf-8").strip()
except Exception:
    logger.warning("Failed to get current git branch", exc_info=True)
    REPO_BRANCH = "dev"

github_cache_result: dict[str, Any] = {}
github_cache_event: dict[str, Event] = {}


def call_github_api(url):
    if url in github_cache_event:
        github_cache_event[url].wait()
        return github_cache_result[url]

    github_cache_event[url] = Event()
    for _ in range(3):
        resp = session.get(url)
        if resp.status_code == 200:
            github_cache_result[url] = resp.json()
        elif resp.status_code == 403 and "X-RateLimit-Reset" in resp.headers:
            reset_time = int(resp.headers["X-RateLimit-Reset"])
            sleep_seconds = max(0, reset_time - time.time()) + 1
            logger.info(f"[dim]Waiting {sleep_seconds:.0f} seconds[/dim]")
            time.sleep(sleep_seconds)
        else:
            break

    github_cache_event[url].set()
    return github_cache_result[url]


logger.info("Loading sources")
ctx.logger.setup(2)
ctx.config.load()
ctx.sources.load(False)
ctx.sources.ensure_load()

logger.info("Getting contributors")
repo_data = call_github_api("https://api.github.com/repos/lncrawl/lightnovel-crawler/contributors")
repo_contribs = {x["login"]: x for x in repo_data}

logger.info("Loading username cache")
username_cache = {}
try:
    username_cache = json.loads(CONTRIB_CACHE_FILE.read_text(encoding="utf-8"))
except Exception:
    logger.error("Could not load username cache", exc_info=True)


def search_user_by(query):
    try:
        data = call_github_api(f"https://api.github.com/search/users?q={query}")
        for item in data["items"]:
            login = item["login"]
            if login in repo_contribs:
                logger.info(f"Search result: {unquote_plus(query)} | {login}")
                return login
    except Exception:
        logger.warning(f"Failed to resolve user by query: {query}", exc_info=True)
        return ""


def git_history(file_path, sep="|~|") -> list[dict[Any, Any]]:
    result = []
    try:
        # cmd = f'git log -1 --diff-filter=ACMT --pretty="%at{sep}%aN{sep}%aE{sep}%s" "{file_path}"'
        cmd = f'git log --follow --diff-filter=ACMT --pretty="%at{sep}%aN{sep}%aE{sep}%s" "{file_path}"'
        logs = subprocess.check_output(cmd, shell=True).decode("utf-8").strip()
        for line in logs.splitlines(False):
            rows = line.strip().split(sep, maxsplit=4)
            if len(rows) == 4:
                result.append(
                    {
                        "time": int(rows[0]),
                        "author": rows[1],
                        "email": rows[2],
                        "subject": rows[3],
                    }
                )
    except Exception:
        logger.warning(f"Failed to get git history: {file_path}", exc_info=True)
    return result


def process_contributors(history):
    contribs = set()
    for data in history:
        author = data["author"]
        email = data["email"]
        if author in username_cache:
            contribs.add(username_cache[author])
            continue
        if email in username_cache:
            contribs.add(username_cache[email])
            continue
        if author in repo_contribs:
            username_cache[author] = author
            username_cache[email] = author
            contribs.add(author)
            continue
        if session.head(f"https://github.com/{author}/{REPO_NAME}").status_code == 200:
            username_cache[author] = author
            username_cache[email] = author
            contribs.add(author)
            continue
        name = search_user_by(quote_plus(f"{email} in:email"))
        if name in repo_contribs:
            username_cache[author] = name
            username_cache[email] = name
            contribs.add(name)
            continue
        name = search_user_by(quote_plus(f"{author} in:name"))
        if name in repo_contribs:
            username_cache[author] = name
            username_cache[email] = name
            contribs.add(name)
            continue
        username_cache[author] = None
        username_cache[email] = None
    return sorted(filter(None, contribs))


def process_info(info: CrawlerInfo):
    logger.info(f"[cyan]{info.id}[/cyan] {info.file_path}")
    history = git_history(info.file_path)
    if history:
        info.version = history[0]["time"]
        info.total_commits = len(history)
        info.contributors = process_contributors(history)

    INDEX_DATA["crawlers"][info.id] = info.model_dump()
    for url in info.base_urls:
        INDEX_DATA["supported"][url] = info.id


logger.info("Loading crawlers")
futures = []
visited = set()
taskman = TaskManager(42)
ctx.sources._taskman = taskman
for crawler in batch_import(*sorted(SOURCES_FOLDER.glob("**/*.py"))):
    info = create_crawler_info(crawler)
    if info.id in visited:
        continue
    visited.add(info.id)
    task = taskman.submit_task(process_info, info)
    futures.append(task)
taskman.resolve_futures(futures, disable_bar=True)
taskman.close()

# =========================================================================================== #
# Published definitions. The ones that work are listed below, and never written to the index.
# =========================================================================================== #

logger.info("Loading the published definitions")
definitions: dict[str, CrawlerInfo] = {}
taken = {extract_host(url) for url in INDEX_DATA["supported"]}
with TemporaryDirectory() as folder:
    archive = Path(folder) / "sources.zip"
    archive.write_bytes(session.get(PUBLISHED + "sources.zip").raise_for_status().content)
    unpack_specs(archive, Path(folder))
    for host, spec in load_specs(Path(folder)).items():
        if host not in taken:
            definitions[f"https://{host}/"] = create_crawler_info(spec)
    # Releases before 4.14.1 learn from the index which sites are turned off.
    for host, reason in load_disabled(Path(folder)).items():
        if host not in taken:
            INDEX_DATA["rejected"][f"https://{host}/"] = reason
logger.info(f"{len(definitions)} definitions.")

INDEX_DATA["crawlers"] = dict(sorted(INDEX_DATA["crawlers"].items()))
INDEX_DATA["rejected"] = dict(sorted(INDEX_DATA["rejected"].items()))
INDEX_DATA["supported"] = dict(sorted(INDEX_DATA["supported"].items()))
INDEX_DATA["contributors"] = dict(sorted(repo_contribs.items()))

logger.info(
    f"{len(INDEX_DATA['crawlers'])} crawlers. "
    f"{len(INDEX_DATA['supported'])} supported urls. "
    f"{len(INDEX_DATA['rejected'])} rejected urls."
)

logger.info("Saving index files")
index_file_content = json.dumps(INDEX_DATA, indent=2, ensure_ascii=False).encode()
INDEX_FILE.write_bytes(index_file_content)

minified_index_file_content = json.dumps(INDEX_DATA, ensure_ascii=False).encode()
INDEX_ZIP_FILE.write_bytes(gzip.compress(minified_index_file_content))

username_cache_content = json.dumps(username_cache, indent=2, ensure_ascii=False).encode()
CONTRIB_CACHE_FILE.write_bytes(username_cache_content)

# =========================================================================================== #
# Update SOURCES.md
# =========================================================================================== #

# Make groups by language codes
grouped_crawlers: dict[Any, Any] = {}
grouped_supported: dict[Any, Any] = {}

for crawler_id, crawler in INDEX_DATA["crawlers"].items():
    ln_code = crawler["file_path"].split("/")[1]
    if ln_code not in language_codes:
        ln_code = ""
    grouped_crawlers[crawler_id] = ln_code

for link, crawler_id in INDEX_DATA["supported"].items():
    ln_code = grouped_crawlers[crawler_id]
    grouped_supported.setdefault(ln_code, {})
    grouped_supported[ln_code][link] = crawler_id

for link, info in definitions.items():
    ln_code = info.language if info.language in language_codes else ""
    grouped_supported.setdefault(ln_code, {})[link] = info

source_count = len(INDEX_DATA["supported"]) + len(definitions)

logger.info("Rendering supported and rejected source list for SOURCES.md")

with open(SOURCES_DOC_FILE, encoding="utf8") as fp:
    sources_text = fp.read()

before, supported, after = sources_text.split(SUPPORTED_SOURCE_LIST_QUE)

supported = "\n\n"
supported += (
    f"We are supporting {source_count} sources with {len(INDEX_DATA['crawlers'])} crawlers "
    f"and {len(definitions)} [definitions](https://github.com/{REPO_OWNER}/sources)."
)

for ln_code, links in sorted(grouped_supported.items(), key=lambda x: x[0]):
    assert isinstance(links, dict)
    language = language_codes.get(ln_code, "Unknown")
    supported += "\n\n"
    supported += f"### `{ln_code or '~'}` {language}"
    supported += "\n\n"
    supported += "<table>\n<tbody>\n"
    supported += "<tr>"
    supported += "<th></th>\n"
    supported += "<th>Source URL</th>\n"
    supported += "<th>Version</th>\n"
    # supported += '<th>Created At</th>\n'
    supported += "<th>Contributors</th>\n"
    supported += "</tr>\n"
    for url, crawler_id in sorted(links.items(), key=lambda x: x[0]):
        if url in definitions:
            info = {**crawler_id.model_dump(), "total_commits": "definition"}
            source_url = f"{DEFINITIONS_URL}/{Path(info['file_path']).name}"
        else:
            info = INDEX_DATA["crawlers"][crawler_id]
            source_url = f"{REPO_URL}/blob/{REPO_BRANCH}/{info['file_path']}"
        last_update = (
            datetime.fromtimestamp(info["version"])
            .astimezone(timezone.utc)
            .strftime(
                "%d %B %Y %I:%M:%S %p (UTC+0)",
            )
        )

        supported += "<tr>"

        supported += "<td>"
        supported += '<span title="Contains machine translations">%s</span>' % (
            "🤖" if info["has_mtl"] else ""
        )
        supported += '<span title="Supports searching">%s</span>' % (
            "🔍" if info["can_search"] else ""
        )
        supported += '<span title="Supports login">%s</span>' % ("🔑" if info["can_login"] else "")
        supported += '<span title="Contains manga/manhua/manhwa">%s</span>' % (
            "🖼️" if info["has_manga"] else ""
        )
        supported += "</td>\n"

        supported += f'<td><a href="{url}" target="_blank">{url}</a></td>\n'
        supported += (
            f'<td><a href="{source_url}" title="{last_update}">{info["total_commits"]}</a></td>\n'
        )
        supported += "<td>{}</td>\n".format(
            " ".join(
                [
                    '<a href="{}"><img src="{}&s=24" alt="{}" height="24"/></a>'.format(
                        c["html_url"], c["avatar_url"], c["login"]
                    )
                    for c in sorted(
                        [repo_contribs[x] for x in info["contributors"] if x in repo_contribs],
                        key=lambda x: -x["contributions"],
                    )
                ]
            )
        )
        supported += "</tr>\n"
    supported += "</tbody>\n</table>\n"

sources_text = SUPPORTED_SOURCE_LIST_QUE.join([before, supported, after])

logger.info("Generated supported sources list.")

before, rejected, after = sources_text.split(REJECTED_SOURCE_LIST_QUE)
rejected = "\n\n"
rejected += f"We have rejected {len(INDEX_DATA['rejected'])} sources due to the following reasons."
rejected += "\n\n"
rejected += "<table>\n<tbody>\n"
rejected += "<tr>"
rejected += "<th>Source URL</th>\n"
rejected += "<th>Rejection Cause</th>\n"
rejected += "</tr>\n"
for url, cause in sorted(INDEX_DATA["rejected"].items(), key=lambda x: x[0]):
    rejected += "<tr>"
    rejected += f'<td><a href="{url}" target="_blank">{url}</a></td>\n'
    rejected += f"<td>{escape(cause, quote=False)}</td>\n"
    rejected += "</tr>\n"
rejected += "</tbody>\n</table>\n\n"
sources_text = REJECTED_SOURCE_LIST_QUE.join([before, rejected, after])

logger.info("Generated rejected sources list.")
SOURCES_DOC_FILE.write_bytes(sources_text.encode())

# =========================================================================================== #
# Update README.md
# =========================================================================================== #

with open(README_FILE, encoding="utf8") as fp:
    readme_text = fp.read()

language_count = len([code for code in grouped_supported if code])

before, count_text, after = readme_text.split(SOURCE_COUNT_QUE)
count_text = "\n\n"
count_text += (
    f"Currently **{source_count} sources** across {language_count} languages, "
    f"served by **{len(INDEX_DATA['crawlers'])} crawlers** "
    f"and **{len(definitions)} definitions**."
)
count_text += "\n\n"
readme_text = SOURCE_COUNT_QUE.join([before, count_text, after])

logger.info("Generated source count.")

before, help_text, after = readme_text.split(HELP_RESULT_QUE)

output = subprocess.check_output(
    [sys.executable, "lncrawl", "-h"],
    cwd=WORKDIR,
).decode("utf-8")
output = re.sub(r"\x1b\[[0-9;\r]*m", "", output.strip())

help_text = "\n\n"
help_text += "```text\n"
help_text += "$ lncrawl -h\n"
help_text += output
help_text += "\n```\n\n"

readme_text = HELP_RESULT_QUE.join([before, help_text, after])

logger.info("Generated help command output.")
README_FILE.write_bytes(readme_text.encode())
