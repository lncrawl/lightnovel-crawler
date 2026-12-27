#!/usr/bin/env python3
"""
Write the lists of supported and turned-off sites, from the published definitions.

Releases before 4.15.0 read `sources/_index.zip` from the `dev` branch to learn which sites are
turned off, so it keeps its place and its format, although no crawlers are listed in it any more.
They refuse every site under `rejected`, even one that the Python crawlers they came with can read.
"""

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
import time
from typing import Any

import httpx

try:
    path = os.path.realpath(os.path.abspath(__file__))
    sys.path.insert(0, os.path.dirname(os.path.dirname(path)))
    from lncrawl.assets.languages import language_codes
    from lncrawl.context import ctx
    from lncrawl.server.models import CrawlerInfo
    from lncrawl.services.sources.helper import create_crawler_info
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

README_FILE = WORKDIR / "README.md"
SOURCES_DOC_FILE = WORKDIR / "SOURCES.md"
SUPPORTED_SOURCE_LIST_QUE = "<!-- auto generated supported sources list -->"
REJECTED_SOURCE_LIST_QUE = "<!-- auto generated rejected sources list -->"
SOURCE_COUNT_QUE = "<!-- auto generated source count -->"
HELP_RESULT_QUE = "<!-- auto generated command line output -->"

DEFINITIONS_REPO = "https://github.com/lncrawl/sources"
DEFINITIONS_URL = f"{DEFINITIONS_REPO}/blob/main/specs"

# Turned off because no definition can read them, but the crawlers in 4.14.0 still do. They are left
# out of the index, which only older releases follow, and stay listed as rejected in SOURCES.md.
# Each was read with 4.14.0 on 2026-12-27. Add a host here only after doing the same.
READ_BY_OLD_CRAWLERS = {
    "author.today",  # free works
    "ixdzs8.tw",
    "m.webnovel.com",  # free chapters
    "tw.m.ixdzs.com",
    "webnovel.com",  # free chapters
}

# =========================================================================================== #
# The index data
# =========================================================================================== #

session = httpx.Client(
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

ctx.logger.setup(2)
ctx.config.load()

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
# Published definitions. Those that work are listed in the documents, and never in the index.
# =========================================================================================== #

assert SOURCES_FOLDER.is_dir()

logger.info("Loading the published definitions")
definitions: dict[str, CrawlerInfo] = {}
rejected_urls: dict[str, str] = {}
with TemporaryDirectory() as folder:
    archive = Path(folder) / "sources.zip"
    archive.write_bytes(session.get(PUBLISHED + "sources.zip").raise_for_status().content)
    unpack_specs(archive, Path(folder))
    for host, spec in load_specs(Path(folder)).items():
        definitions[f"https://{host}/"] = create_crawler_info(spec)
    for host, reason in sorted(load_disabled(Path(folder)).items()):
        rejected_urls[f"https://{host}/"] = reason
        if host not in READ_BY_OLD_CRAWLERS:
            INDEX_DATA["rejected"][f"https://{host}/"] = reason

logger.info(f"{len(definitions)} definitions. {len(rejected_urls)} rejected urls.")
if not definitions:
    logger.error("No definition could be loaded")
    exit(1)

logger.info("Saving index files")
index_file_content = json.dumps(INDEX_DATA, indent=2, ensure_ascii=False).encode()
INDEX_FILE.write_bytes(index_file_content)

minified_index_file_content = json.dumps(INDEX_DATA, ensure_ascii=False).encode()
INDEX_ZIP_FILE.write_bytes(gzip.compress(minified_index_file_content))

# =========================================================================================== #
# Update SOURCES.md
# =========================================================================================== #

# Make groups by language codes
grouped_supported: dict[str, dict[str, CrawlerInfo]] = {}
for link, info in definitions.items():
    ln_code = info.language if info.language in language_codes else ""
    grouped_supported.setdefault(ln_code, {})[link] = info

logger.info("Rendering supported and rejected source list for SOURCES.md")

with open(SOURCES_DOC_FILE, encoding="utf8") as fp:
    sources_text = fp.read()

before, supported, after = sources_text.split(SUPPORTED_SOURCE_LIST_QUE)

supported = "\n\n"
supported += (
    f"We are supporting {len(definitions)} sources, "
    f"each with a [definition]({DEFINITIONS_REPO}) of its own."
)

for ln_code, links in sorted(grouped_supported.items(), key=lambda x: x[0]):
    language = language_codes.get(ln_code, "Unknown")
    supported += "\n\n"
    supported += f"### `{ln_code or '~'}` {language}"
    supported += "\n\n"
    supported += "<table>\n<tbody>\n"
    supported += "<tr>"
    supported += "<th></th>\n"
    supported += "<th>Source URL</th>\n"
    supported += "<th>Definition</th>\n"
    supported += "</tr>\n"
    for url, info in sorted(links.items(), key=lambda x: x[0]):
        file_name = Path(info.file_path).name

        supported += "<tr>"

        supported += "<td>"
        supported += '<span title="Contains machine translations">%s</span>' % (
            "🤖" if info.has_mtl else ""
        )
        supported += '<span title="Supports searching">%s</span>' % (
            "🔍" if info.can_search else ""
        )
        supported += '<span title="Supports login">%s</span>' % ("🔑" if info.can_login else "")
        supported += '<span title="Contains manga/manhua/manhwa">%s</span>' % (
            "🖼️" if info.has_manga else ""
        )
        supported += "</td>\n"

        supported += f'<td><a href="{url}" target="_blank">{url}</a></td>\n'
        supported += f'<td><a href="{DEFINITIONS_URL}/{file_name}">{file_name}</a></td>\n'
        supported += "</tr>\n"
    supported += "</tbody>\n</table>\n"

sources_text = SUPPORTED_SOURCE_LIST_QUE.join([before, supported, after])

logger.info("Generated supported sources list.")

before, rejected, after = sources_text.split(REJECTED_SOURCE_LIST_QUE)
rejected = "\n\n"
rejected += f"We have rejected {len(rejected_urls)} sources due to the following reasons."
rejected += "\n\n"
rejected += "<table>\n<tbody>\n"
rejected += "<tr>"
rejected += "<th>Source URL</th>\n"
rejected += "<th>Rejection Cause</th>\n"
rejected += "</tr>\n"
for url, cause in rejected_urls.items():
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
count_text += f"Currently **{len(definitions)} sources** across {language_count} languages."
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
