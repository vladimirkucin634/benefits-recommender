.PHONY: install format format-check lint typecheck test check fix pre-commit

UV := UV_CACHE_DIR=.cache/uv uv
PRE_COMMIT := PRE_COMMIT_HOME=.cache/pre-commit $(UV) run pre-commit

install:
	$(UV) sync --dev

format:
	$(UV) run ruff format .

format-check:
	$(UV) run ruff format --check .

lint:
	$(UV) run ruff check .

typecheck:
	$(UV) run mypy

test:
	$(UV) run pytest

check: format-check lint typecheck test

fix:
	$(UV) run ruff format .
	$(UV) run ruff check --fix .
	$(UV) run ruff format .

pre-commit:
	$(PRE_COMMIT) install --install-hooks
