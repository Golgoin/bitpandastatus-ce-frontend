# AGENTS.md

Agent-facing notes for working in this repository.

## Project summary

This repo runs three long-lived services:

1. **Fetcher** (`src/fetcher.py`)  
   Polls Bitpanda endpoints + Fusion websocket snapshot, detects changes, writes to DB, and enqueues notifications.
2. **API** (`src/api.py`)  
   Exposes read endpoints and webhook ingestion (`/api/webhook/{webhook_token}`) with deduplication and outbox enqueue.
3. **Notifier** (`src/notifier.py`)  
   Polls notification outbox rows and sends Telegram messages.

Persistence is PostgreSQL via `src/db.py`.

## Tech stack

- Python 3.12+
- FastAPI + Uvicorn
- APScheduler (async)
- aiohttp
- psycopg2 (threaded connection pool)
- Pydantic + PyYAML

## Repository map

- `src/api.py` - REST API + webhook handler
- `src/fetcher.py` - scheduled jobs and change processing
- `src/db.py` - schema creation + CRUD/upsert helpers
- `src/notifier.py` - outbox polling worker for Telegram sends
- `src/telegram_bot.py` - formatting and Telegram send logic
- `src/config.py` - loads `config.yaml`
- `src/utils.py` - timestamp/text/type helpers
- `config.yaml` - feature toggles and fetch intervals
- `.env.example` - required environment variable keys

## Important runtime caveats

1. **Import style requires PYTHONPATH or src working dir**  
   Source files import siblings as `from db import ...` / `from config import ...`.
   - From repo root, use: `PYTHONPATH=src ...`
   - Or run commands from inside `src/`

2. **`.env` is auto-loaded by `src/config.py`**  
   The loader reads repository-root `.env` via `load_dotenv()`. Manual export via shell/process manager is still supported.

3. **No formal migration system**  
   `Database.create_tables()` runs on startup and includes schema adjustments inline.

## Production API security runtime (2026-10-22)

The deployed API has been migrated independently to a dedicated, versioned Python environment: FastAPI **0.159.1**, Starlette **1.9.0**, Uvicorn **0.54.0**, Pydantic **2.14.1** and aiohttp **3.14.5**, plus patched supporting libraries. Its systemd unit retains `src.api:app --host 127.0.0.1 --port 8001`, the original working directory/PYTHONPATH/environment file, and existing startup behavior.

**Fetcher and notifier were NOT migrated or restarted**: they retain the original shared `venv`. Do not overwrite that live venv underneath them. The old `requirements.txt` remains for those legacy workers; use `requirements-api.in` and the complete wheel-hash-pinned `requirements-api.lock` for the patched API. Build a new versioned candidate environment rather than pip-upgrading either active environment in place.

Production-safe validation must not execute the initial-install/write checks below literally: `Database.initialize()` creates tables and lifespan registers pinned OHLC assets; `/internal/ohlc/{pid}` also writes tracking/cache state on GET. Stage with these writes disabled and `default_transaction_read_only=on` verified; test mocked webhook/outbox behavior without real notifications, and restrict live smoke tests to known read-only endpoints. Both baseline and new-environment suites passed all **32 tests**; actual read-only endpoint JSON matched in staging. New runtime OSV audit had zero matches at deployment.

The API change did not alter application code, schema code, config.yaml, secrets, notification logic or source requirements for the workers. A verified logical DB dump and original unit/runtime are retained. Rollback is an emergency measure that reintroduces vulnerable dependencies.

## Standard local run commands

```bash
# API
PYTHONPATH=src uvicorn api:app --host 127.0.0.1 --port 8001

# Fetcher
PYTHONPATH=src python src/fetcher.py

# Notifier
PYTHONPATH=src python src/notifier.py
```

## Configuration surfaces

### Environment variables

- DB: `DB_NAME`, `DB_USER`, `DB_PASSWORD`, `DB_HOST`, `DB_PORT`
- Telegram: `STATUS_UPDATE_BOT_TOKEN`, `STATUS_UPDATE_CHANNEL_ID`, `STATUS_UPDATE_TEST_CHANNEL_ID`
- Bitpanda auth: `BITPANDA_ACCESS_TOKEN`, `BITPANDA_API_KEY`, `FUSION_API_KEY`
- Webhook security: `WEBHOOK_TOKEN`, `STATUSPAGE_PAGE_ID`
- Notifier: `NOTIFIER_POLL_INTERVAL_SECONDS`, `NOTIFIER_BATCH_SIZE`, `NOTIFIER_MAX_ATTEMPTS`, `NOTIFIER_METRICS_LOG_INTERVAL_SECONDS`

### `config.yaml`

- `fetchers`: enable/disable each fetch loop
- `intervals`: polling intervals (seconds)
- `notifications.enabled`: master switch for Telegram sends
- `scheduler`: APScheduler job defaults (`max_instances`, `coalesce`, `misfire_grace_time`)
- `fetcher_network`: HTTP timeouts/retries plus error cooldown and recovery alerts

## Behavior details to preserve

- Webhook dedupe key generation in `api._build_webhook_event_key()`
- Grouped change notifications in `fetcher._process_and_notify()`
- Omit false/zero fields in `/api/settings` response
- Rotation logs under `logs/*.log`

## Validation checklist after changes

- API imports and starts with `PYTHONPATH=src`
- Fetcher starts and scheduler registers jobs
- Notifier starts and polls outbox
- `/api/settings`, `/api/status`, `/api/updates`, `/api/networks`, `/api/networks/{pid}` return expected JSON
- New DB writes appear in `assets`, `component_updates`, `fetcher_status`, `notification_outbox`

## Coding conventions in this repo

- Keep changes minimal and focused
- Reuse `Database` methods for persistence
- Log through existing module loggers
- Preserve async behavior (avoid blocking network paths)
- Keep docs in sync when commands/config/scripts change
