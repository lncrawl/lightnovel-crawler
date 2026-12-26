# =============================================================================
# Lightnovel Crawler — developer tasks (uv, git, docker)
# =============================================================================

.PHONY: all \
	version clean ensure-uv clone-sources setup sync install upgrade \
	major minor patch \
	lint lint-fix start dev watch app \
	index-gen check-sources \
	fetch-specs build-wheel build-exe build-installer build \
    docker-build docker-up docker-down docker-logs \
	remove-tag push-tag push-tag-force \
	add-dep add-dev rm-dep rm-dev

# --- uv executable (PATH, else default install location) ---------------------
ifeq ($(OS),Windows_NT)
  PS := powershell -NoProfile -Command
  VERSION := $(shell $(PS) "(Get-Content lncrawl/VERSION).Trim()")
  UV := $(subst \,/,$(or $(firstword $(shell where.exe uv)),$(USERPROFILE)/.local/bin/uv.exe))
else
  VERSION := $(shell cat lncrawl/VERSION | tr -d '\n')
  UV := $(shell command -v uv 2>/dev/null || echo "$(HOME)/.local/bin/uv")
endif

# Same flags everywhere so `add-dep` / `install` / `sync` match.
UV_SYNC_FLAGS := --all-extras --all-groups

# Package name for: make add-dep <pkg>  (second goal; see %-catchall below)
ifneq ($(filter add-dep add-dev rm-dep rm-dev,$(MAKECMDGOALS)),)
  PKG := $(word 2,$(MAKECMDGOALS))
endif

# =============================================================================
# Default
# =============================================================================

all: install

# =============================================================================
# Git — info, release tags
# =============================================================================

version:
	@echo Lightnovel Crawler: $(VERSION)

remove-tag:
	git diff --exit-code HEAD
	git tag -d "v$(VERSION)"

push-tag:
	git diff --exit-code HEAD
	git tag "v$(VERSION)"
	@git push -f --tags

push-tag-force: remove-tag push-tag

# =============================================================================
# Cleanup
# =============================================================================

clean:
ifeq ($(OS),Windows_NT)
	@powershell -Command "try { Remove-Item -ErrorAction SilentlyContinue -Recurse -Force .venv, logs, build, dist } catch {}; exit 0"
	@powershell -Command "Get-ChildItem -ErrorAction SilentlyContinue -Recurse -Directory -Filter '*.egg-info' | Remove-Item -Recurse -Force"
	@powershell -Command "Get-ChildItem -ErrorAction SilentlyContinue -Recurse -Directory -Filter '__pycache__' | Remove-Item -Recurse -Force"
else
	@rm -rf .venv logs build dist
	@find . -depth -name '*.egg-info' -type d -exec rm -rf '{}' \; 2>/dev/null || true
	@find . -depth -name '__pycache__' -type d -exec rm -rf '{}' \; 2>/dev/null || true
endif

# =============================================================================
# uv — bootstrap & version file (X.Y.Z)
# =============================================================================

ensure-uv:
ifeq ($(OS),Windows_NT)
	@$(UV) --version || powershell -NoProfile -ExecutionPolicy Bypass -c "irm https://astral.sh/uv/install.ps1 | iex"
else
	@$(UV) --version || curl -LsSf https://astral.sh/uv/install.sh | sh
endif

major: ensure-uv
	@$(UV) run python ./scripts/bump.py major

minor: ensure-uv
	@$(UV) run python ./scripts/bump.py minor

patch: ensure-uv
	@$(UV) run python ./scripts/bump.py patch

# The source definitions live in a repository of their own. The app uses a checkout next to this
# one when there is one, and then leaves updating it to you.
clone-sources:
ifeq ($(OS),Windows_NT)
	@if exist ..\sources (echo ../sources is already there) else (git clone https://github.com/lncrawl/sources.git ../sources)
else
	@test -e ../sources && echo "../sources is already there" || git clone https://github.com/lncrawl/sources.git ../sources
endif

setup: ensure-uv clone-sources

sync:
	$(UV) sync $(UV_SYNC_FLAGS)

install: ensure-uv sync

upgrade: ensure-uv
	$(UV) lock --upgrade

# =============================================================================
# Python — lint, server, scaffolding
# =============================================================================

lint:
	@$(UV) run pyright lncrawl
	@$(UV) run ruff format --diff --check
	@$(UV) run ruff check
# 	@$(UV) run pyright sources

lint-fix:
	@$(UV) run ruff check --fix
	@$(UV) run ruff format

start:
	$(UV) run python -m lncrawl -ll server

dev:
	$(UV) run python -m lncrawl -ll server --watch

watch: dev

app:
	$(UV) run python -m lncrawl -ll app

index-gen:
	$(UV) run python scripts/index_gen.py
	
check-sources:
	$(UV) run python scripts/check_sources.py

# =============================================================================
# Build — wheel, PyInstaller
# =============================================================================

# Carried by the build, so that a new install has its sources before it has been online.
fetch-specs:
	curl -fsSL -o lncrawl/specs.zip https://lncrawl.github.io/sources/sources.zip

build-wheel:
	$(UV) run python -m build -w

build-exe:
	$(UV) run python setup_pyi.py

build-installer:
ifeq ($(OS),Windows_NT)
	$(PS) "& 'C:\Program Files (x86)\Inno Setup 6\ISCC.exe' 'installer\installer.iss' '/DMyAppVersion=$(VERSION)'"
else
	@if [ "$$(uname)" = "Darwin" ]; then \
		$(UV) run python setup_pyi.py --dmg; \
	else \
		echo "Skipping installer build (Windows and macOS only)"; \
	fi
endif

build: version install fetch-specs build-wheel build-exe build-installer

# =============================================================================
# Docker
# =============================================================================

docker-build:
	docker build -t lncrawl .

docker-up:
	docker compose up -d

docker-down:
	docker compose down

docker-logs:
	docker compose logs -f

# =============================================================================
# Dependencies — usage: make add-dep <package>
# =============================================================================

add-dep: ensure-uv
	@test -n "$(PKG)" || (echo >&2 "Usage: make add-dep <package>"; exit 1)
	$(UV) add $(PKG)
	$(UV) sync $(UV_SYNC_FLAGS)

add-dev: ensure-uv
	@test -n "$(PKG)" || (echo >&2 "Usage: make add-dev <package>"; exit 1)
	$(UV) add --optional dev $(PKG)
	$(UV) sync $(UV_SYNC_FLAGS)

rm-dep: ensure-uv
	@test -n "$(PKG)" || (echo >&2 "Usage: make rm-dep <package>"; exit 1)
	$(UV) remove $(PKG)
	$(UV) sync $(UV_SYNC_FLAGS)

rm-dev: ensure-uv
	@test -n "$(PKG)" || (echo >&2 "Usage: make rm-dev <package>"; exit 1)
	$(UV) remove --optional dev $(PKG)
	$(UV) sync $(UV_SYNC_FLAGS)

# Ignore the second word (package name) as a nested target
%:
	@:
