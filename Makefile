VENV := .venv/bin

.PHONY: install check lint typecheck test check-real check-real-save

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

# The weekly plan and page times on a frozen copy of your own data (data/check).
check-real:
	$(VENV)/python -m industrytool.realcheck

check-real-save:
	$(VENV)/python -m industrytool.realcheck --save
