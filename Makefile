UV ?= uv
RUN = $(UV) run --locked
BENCH_URL ?= http://127.0.0.1:8000

.PHONY: install dev run test lint format typecheck check build benchmark

install:
	$(UV) sync --locked

dev:
	$(RUN) python -m app.main --reload

run:
	$(RUN) python -m app.main

test:
	$(RUN) python -m pytest --cov --cov-report=term-missing

lint:
	$(RUN) ruff format --check .
	$(RUN) ruff check .

format:
	$(RUN) ruff format .

typecheck:
	$(RUN) pyright

check: lint typecheck test

build:
	bash scripts/build.sh

benchmark:
	$(RUN) python scripts/benchmark.py --url $(BENCH_URL) --mode all --output dist/benchmark-report.json
