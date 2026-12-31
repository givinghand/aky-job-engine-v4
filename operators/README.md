# AKY V4 Modular Operators (`operators/`)

Platform-independent, **Cloud-First** operator layer integrated directly into `aky-job-engine-v4`.
Shares the single V3 Bridge API contract (`docs/bridge.openapi.yaml`), single Supabase database,
and single central queue without duplicating CV generation, Gmail, collectors, or Supabase logic.

## Modular Layout

- `operators/core/`: Shared platform-independent engine
  - `config.py`: `OperatorConfig` (`DRY_RUN` default), `RuntimeTarget` (`cloud` | `local`), non-PII structured event logging
  - `locking.py`: Cross-platform advisory file lock (`fcntl.flock` on Linux/macOS, `msvcrt.locking` on Windows); Supabase `aky.job_leases` remains authoritative
  - `tempfiles.py`: Cross-platform secure temporary workspace with zero-overwrite cleanup
  - `bridge_client.py`: Contract-strict V3 Bridge HTTP client (`doctor`, `queue`, `status`, `intake`, `claim`, `heartbeat`, `jd`, `fetch_pack`, `report_result`, `release`)
  - `pdf_upload.py`: In-memory `Buffer` PDF validation, V18 SHA-256 pack verification, Playwright `setInputFiles({name, mimeType, buffer})` payload builder, and multipart encoder
  - `auth.py`: Modular authentication adapters (OAuth2 / documented session tokens), restricted-platform `MANUAL_HANDOFF`, `AUTH_REQUIRED` on expiry, CAPTCHA/MFA hard-stop, and per-platform fault isolation
  - `workflow.py`: Shared execution loop with duplicate-application prevention and DRY_RUN/LIVE isolation
  - `batch.py`: Batch operator: works through a list, isolates failing jobs, pauses and resumes; the state lives in the database
  - `answers.py`: Form question to the name of an approved answer; no match means that the owner is asked
  - `browser_portal.py`, `form_portal.py`: DRY_RUN drivers for the synthetic portal, with Chrome (Playwright) or without a browser
  - `rehearsal.py`: Ten invented applications with faults and a stop in the middle
  - `synthetic_portal.py`: Cross-platform loopback synthetic career portal for automated E2E tests
- `operators/cloud/`: Cloud-First executor targeting Google-managed Remote Agents (`runner.py`, `remote_agent_config.yaml`)
- `operators/local/`: Optional Linux/Windows workstation executor (`runner.py`, zero PowerShell requirement)
- `operators/cli.py`: Unified Python 3.12 CLI (`python -m operators.cli` / `aky-operator`)

## Quick Start (Linux / Remote Agents & Windows)

```bash
uv sync --frozen --all-extras
uv run --no-sync python -m operators.cli --runtime cloud --mode DRY_RUN synthetic-selftest
uv run --no-sync python -m operators.cli --runtime cloud --mode DRY_RUN auth-check --platform linkedin
```

In the cloud set one secret. Address, operator name and mode come from `cloud/remote_agent_config.yaml`; a variable that is set wins over the file.

```bash
export AKY_SERVICE_SECRET="<service secret, set once>"  # access tokens are fetched and renewed automatically
uv run --no-sync python -m operators.cli --runtime cloud --mode DRY_RUN doctor
uv run --no-sync python -m operators.cli --runtime cloud --mode DRY_RUN status
uv run --no-sync python -m operators.cli --runtime cloud --mode DRY_RUN queue --limit 10
```

## Batch: the standard start

```bash
uv run --no-sync python -m operators.cli go                      # start, or go on with the open batch
uv run --no-sync python -m operators.cli go --max-jobs 25 --max-minutes 40
uv run --no-sync python -m operators.cli rehearsal               # no bridge, no secret
```

In Antigravity the skill `.agents/skills/aky-batch` holds this command: write `/aky-batch`, or `/goal aky-batch becerisini uygula, DONE olana kadar sürdür`.
Exit codes: 0 `DONE`, 3 `PAUSED` (run again), 2 `BLOCKED`, 1 `ERROR`. The rules of a batch are in `docs/BRIDGE.md`, the switches in `docs/MOTORS.md`.

## Guardrails

- `DRY_RUN` is the default mode; `SIM-` receipts are rejected in `LIVE`, and real receipts are rejected in `DRY_RUN`.
- Restricted platforms (`linkedin`, `indeed`, `kariyer.net`, `glassdoor`) always resolve to `MANUAL_HANDOFF`.
- CAPTCHA, MFA, 403 access denial, or unsupported authentication stop immediately with zero bypass attempts.
- Never commit `.env`, tokens, personal profiles, or generated PDFs to this public repository.
