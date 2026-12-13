PYTHON ?= python3

.PHONY: tests lint format

tests:
	$(PYTHON) -m unittest discover -s tests

lint:
	ruff format --check
	ruff check
	ty check

format:
	ruff check --fix-only
	ruff format
