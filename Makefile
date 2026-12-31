DB ?= postgresql://postgres@127.0.0.1:5432/postgres
RUN = DATABASE_URL=$(DB) uv run --no-sync
.PHONY: bootstrap db test lint security-check smoke seed-demo run-local doctor cost-report

bootstrap:
	uv sync --frozen --all-extras
db:
	docker run -d --name aky-db -e POSTGRES_HOST_AUTH_METHOD=trust -p 127.0.0.1:5432:5432 postgres:17-alpine
test:
	TEST_DATABASE_URL=$(DB) uv run --no-sync pytest -q
lint:
	uv run --no-sync ruff check . && uv run --no-sync ruff format --check . && uv run --no-sync mypy
security-check:
	uv run --no-sync python scripts/secret_scan.py && uv run --no-sync bandit -q -r src scripts operators -s B101,B404,B603,B607,B608
smoke seed-demo:
	DRY_RUN=true $(RUN) python scripts/demo.py
run-local:
	$(RUN) python -m aky_job_engine.cli migrate
	DRY_RUN=true $(RUN) python -m aky_job_engine.cli discover
	DRY_RUN=true $(RUN) python -m aky_job_engine.cli process
	DRY_RUN=true $(RUN) python -m aky_job_engine.cli outreach
	$(RUN) python -m aky_job_engine.cli report
doctor:
	$(RUN) python -m aky_job_engine.cli doctor
cost-report:
	$(RUN) python -m aky_job_engine.cli report
