VENV := .venv/bin

.PHONY: install check lint typecheck test

install:
	python3 -m venv .venv
	$(VENV)/pip install -e ".[dev]"

check: lint typecheck test

lint:
	$(VENV)/ruff check src tests
	$(VENV)/ruff format --check src tests

typecheck:
	$(VENV)/mypy src tests

test:
	$(VENV)/pytest --cov=industrytool --cov-report=term-missing
