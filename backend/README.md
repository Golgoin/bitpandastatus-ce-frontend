# Bitpanda Status Backend (Community Edition)

Backend services that monitor Bitpanda asset/status data, store changes in PostgreSQL, expose a FastAPI API, and optionally send Telegram notifications.

## What this project contains

- **`src/fetcher.py`**: scheduled polling jobs for Bitpanda APIs and a Fusion WebSocket pulse
- **`src/api.py`**: FastAPI endpoints + webhook ingestion with deduplication
- **`src/db.py`**: PostgreSQL connection pool, table creation, and data access methods
- **`src/telegram_bot.py`**: Telegram message formatting and delivery
- **`src/notifier.py`**: queued Telegram outbox sender worker

## Features

- Polling fetchers for:
  - settings
  - staking
  - crypto, stock, ETF, and ETC margin availability/leverage
  - Fusion API active-pairs snapshot
  - Broker assets discovery and authoritative buy/sell/deposit/withdraw status
  - crypto deposit/withdraw networks snapshot
- Change detection and grouped update storage
- Webhook ingestion with duplicate-event protection (`webhook_events` table)
- Optional Telegram notifications
- Rotating logs for API, DB, fetcher, notifier, and Telegram bot

## Requirements

- Python **3.12+**
- PostgreSQL **13+**
- Optional (for notifications):
  - `STATUS_UPDATE_BOT_TOKEN`
  - `STATUS_UPDATE_CHANNEL_ID`
  - `STATUS_UPDATE_TEST_CHANNEL_ID` (used when outbox source is `test`)
- Optional (for authenticated Bitpanda endpoints):
  - `BITPANDA_ACCESS_TOKEN`
  - `BITPANDA_API_KEY` (Broker/Public API key with the `Read` scope)
  - `FUSION_API_KEY` (Fusion key with the `Read` scope)

## Production API security update — 2026-10-22

The API now runs in a dedicated, versioned Python environment with **FastAPI 0.159.1 / Starlette 1.9.0 / Uvicorn 0.54.0 / Pydantic 2.14.1 / aiohttp 3.14.5**, alongside patched requests, urllib3, dotenv, YAML, multidict and database-client dependencies. The original fetcher/notifier processes and their existing shared `venv` were deliberately left untouched. No business/API/notification/schema implementation was edited, no valid webhook or test notification was sent, and no git commit was made.

Use the reviewed `requirements-api.in` and full hash-pinned `requirements-api.lock` for the API. The legacy `requirements.txt` remains for the existing workers and is **not** the patched API lock. Install into a **new versioned environment** with `python -m pip install --only-binary=:all: --require-hashes -r requirements-api.lock`; do not pip-upgrade either live environment in place. The current lock records official PyPI binary wheels for this VPS's CPython 3.12/Linux x86-64 platform; the rollout used pip 26.2.2.

Before switching the API unit, verify imports, `pip check`, advisory status, the 32 mocked tests and actual read-only API JSON compatibility in an isolated staging copy. Startup normally creates/checks tables and registers OHLC assets; stage with those writes disabled and independently verified read-only DB connections. In particular, do not use `/internal/ohlc/{pid}` as a read-only smoke test: GET writes tracking/cache state and may fetch OHLC data. Live checks should use settings/status/updates/networks/catalog reads, not real webhook ingestion or notification-outbox writes.

Restart only `bitpanda-api.service`, preserving `127.0.0.1:8001`, working directory, PYTHONPATH and the existing private environment file. Production/public checks passed and the new API runtime had zero OSV matches at deployment. The previous unit, source snapshots, verified database dump and rollout receipts are retained privately. Original worker venv remains available for emergency API rollback, which reintroduces known vulnerable versions. Review worker dependency migration separately rather than assuming this API-only change patched them too.

The generic setup/run examples below are not an instruction to replace the currently deployed API environment or rerun initial database setup.

## Setup

From `backend/`, use disposable local configuration and a development database. The commands in this guide are relative to that directory.

1. Create and activate a virtual environment (use separate ones for API and workers).
   ```bash
   python3 -m venv venv
   source venv/bin/activate
   ```

2. Install dependencies for the selected runtime.
   ```bash
   # Workers only:
   python -m pip install -r requirements.txt
   # OR, in the separate API environment (CPython 3.12, Linux x86-64):
   # python -m pip install --only-binary=:all: --require-hashes -r requirements-api.lock
   ```

3. Create your environment file.
   ```bash
   cp .env.example .env
   ```

4. Fill `.env` with real values.
   - The app auto-loads `.env` from `backend/`.
   - You can still export manually if you prefer:
   ```bash
   set -a
   source .env
   set +a
   ```

5. Adjust `config.yaml` (enable/disable fetchers, intervals, notifications).

## Run

> Important: modules inside `src/` currently use direct imports like `from db import ...`, so run with `PYTHONPATH=src` from `backend/`.

Run API, fetcher, and notifier in separate terminals:

```bash
# Terminal 1: API
PYTHONPATH=src uvicorn api:app --host 127.0.0.1 --port 8001

# Terminal 2: Fetcher
PYTHONPATH=src python src/fetcher.py

# Terminal 3: Notifier (polls notification outbox every 60s by default)
PYTHONPATH=src python src/notifier.py
```

## API

- `GET /api/settings` → assets with active/positive settings and optional sparse `networks` entries. False/zero values are omitted except for explicit zero withdrawal caps.
- `GET /api/status` → last successful run time per fetcher
- `GET /api/updates?limit=<n>` → latest component updates (default: `1000`, clamped to `1..5000`)
- `GET /api/networks` → all assets with their currently mapped deposit/withdraw networks
- `GET /api/networks/{pid}` → one asset by `pid` with its mapped networks
- `GET /api/broker-catalog` → minimal buy-active Broker catalogue for read-only consumers; `/internal/broker-catalog` is the loopback alias
- `POST /api/webhook/{WEBHOOK_TOKEN}` → ingest Statuspage-style webhook payloads (protected route token, notification is queued to outbox). Optional query for local testing: `?notification_source=test` routes notification to `STATUS_UPDATE_TEST_CHANNEL_ID`.

## Database tables (auto-created)

- `assets`
- `networks`
- `asset_networks`
- `component_updates`
- `webhook_events`
- `fetcher_status`
- `notification_outbox`

## Configuration

### Bitpanda endpoints & auth usage

The fetcher uses a mix of public and authenticated Bitpanda endpoints:

- Legacy web endpoint:
  - `https://api.bitpanda.com/v1/assets/settings` (limit-order and maintenance flags only; sends the legacy access token if configured)
- Authenticated (requires credentials):
  - `https://api.public.bitpanda.com/v1/assets` (asset discovery, availability, and buy/sell/deposit/withdraw status)
  - `https://api.public.bitpanda.com/v1/earn/configs` (staking)
  - `https://api.public.bitpanda.com/v1/margin/leverage-multipliers` (per-asset LONG leverage)
  - `https://api.public.bitpanda.com/v1/crypto-networks` (per-asset crypto networks, statuses, fees, and limits)
  - `https://api.fusion.bitpanda.com/v1/pairs` (Fusion asset availability derived from active trading pairs; requires a Fusion API key with `Read` scope)

If you do not provide `BITPANDA_API_KEY`, disable `broker_assets`, `staking`, `margin`, and `networks`. If you do not provide `FUSION_API_KEY`, disable `fusion_api` (see `config.yaml`). Margin and networks use the existing Public API key, not the legacy access token.

**Networks and margin are enabled.** Both jobs look up assets by UUID from the local Broker asset catalog. Run `broker_assets` first to populate it. Margin, networks, staking, and catalog reads share a limit of eight request starts per second, including retries, with a shared cooldown on HTTP 429. Bitpanda's documented ceiling is 50 read requests per second per user; other clients using the same account can still affect that budget.

- **Margin** stores the highest allowed LONG leverage for the API key's user, preserving fractional maxima. It does not report global or close-only availability. The worker checks for due work every minute: up to 100 supported assets per tick (about every 15 minutes per asset) and up to 10 other assets per tick (about once daily). Per-asset timestamps survive restarts. Failed or malformed lookups leave the last good value intact; confirmed unsupported/not-found or a valid empty list clears it. The first successful observation per asset is silent; later support and maximum changes are grouped and queued for Telegram.
- **Networks** use the endpoint's per-network statuses and the fees/minimums already exposed by our API. Existing network IDs and logos are retained when names match (ignoring case and whitespace); new names get stable IDs and no logo. Both `/api/settings` and the `/api/networks` endpoints expose the per-withdrawal and 24-hour caps (`max_withdrawal_amount`, `max_withdrawal_amount_24h`) and `is_default`. Cap strings are denominated in the asset itself: `"0"` means no cap. Unconfigured caps are omitted in `/api/settings` and returned as `null` by `/api/networks`. Other settings fields remain sparse.

Use your own credentials and follow Bitpanda’s terms of service. Avoid sharing tokens in logs or configs.

### `config.yaml`

- `fetchers.*`: enable/disable individual fetch jobs
- `fetchers.broker_assets`: synchronize discovery metadata, `available`, and authoritative buy/sell/deposit/withdraw status from Broker `/v1/assets`. `available` is updated only when the API returns an explicit boolean for the asset.
- `fetchers.statuspage_reconciliation`: reconcile the latest public Statuspage incident states and repair webhook delivery gaps
- `intervals.*`: polling interval in seconds
- `notifications.enabled`: global toggle for Telegram sending
- `fetcher_network.max_attempts` / `fetcher_network.backoff_seconds`: HTTP retry behavior
- `fetcher_network.error_alert_cooldown_seconds`: cooldown for repeated fetcher error alerts
- `fetcher_network.recovery_alerts_enabled`: send one recovery alert after a fetcher recovers

### Statuspage incident reconciliation

Every `intervals.statuspage_reconciliation` seconds, the fetcher repairs missed webhook transitions from the public incident API. Locally active incidents missing from that paginated list are checked through their individual official incident endpoint; list absence alone never closes an incident.

A confirmed HTTP `404` appends a **`removed`** status with the original incident ID/shortlink, the previous status, and the verification time. Historical updates remain unchanged. `removed` means the incident is no longer publicly available, **not** that Bitpanda confirmed a resolution. No public Telegram notification is queued for this inferred state. Timeouts, redirects, authorization errors, server errors, and malformed responses never mark incidents removed. Existing terminal records are not repeatedly probed.

Validation: `PYTHONPATH=src ./venv/bin/python -m pytest -q tests/test_fetcher_statuspage.py` (mocked database and HTTP; no live notifications).

### Environment variables

See `.env.example` for:
- DB connection (`DB_NAME`, `DB_USER`, `DB_PASSWORD`, `DB_HOST`, `DB_PORT`)
- Telegram credentials (`STATUS_UPDATE_BOT_TOKEN`, `STATUS_UPDATE_CHANNEL_ID`, optional `STATUS_UPDATE_TEST_CHANNEL_ID`)
- Bitpanda access token (`BITPANDA_ACCESS_TOKEN`)
- Broker/Public API key (`BITPANDA_API_KEY`)
- Fusion API key (`FUSION_API_KEY`)
- Webhook security (`WEBHOOK_TOKEN`, `STATUSPAGE_PAGE_ID`)
- Notifier tuning (`NOTIFIER_POLL_INTERVAL_SECONDS`, `NOTIFIER_BATCH_SIZE`, `NOTIFIER_MAX_ATTEMPTS`, `NOTIFIER_METRICS_LOG_INTERVAL_SECONDS`)

### Nginx rate limiting

Apply per-IP rate limits in your nginx config for:
- `POST /api/webhook/{token}`
- `GET /api/settings`
- `GET /api/status`
- `GET /api/updates`

After applying changes:
```bash
sudo nginx -t && sudo systemctl reload nginx
```

## Logs

Written to `logs/`:
- `api.log`
- `db.log`
- `fetcher.log`
- `notifier.log`
- `telegram_bot.log`

## Contributing

Please see [CONTRIBUTING.md](../CONTRIBUTING.md). PRs require approval from **@Golgoin**.

## License

MIT. See [LICENSE](../LICENSE).
