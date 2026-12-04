# Bitpanda Status Backend (Community Edition)

Backend services that monitor Bitpanda asset/status data, store changes in PostgreSQL, expose a FastAPI API, and optionally send Telegram notifications. See the [monorepo overview](../README.md) and [Next.js frontend](../frontend/README.md).

## What this project contains

- **`src/fetcher.py`**: scheduled HTTP polling for Bitpanda data, including Fusion active pairs, and Statuspage incident reconciliation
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
- Webhook ingestion with duplicate-event protection: the event key, status update, and notification outbox entry commit together when applicable
- Optional Telegram notifications
- Rotating logs for API, DB, fetcher, notifier, and Telegram bot

## Requirements

- Python **3.12** (the API lock targets CPython 3.12 on Linux x86-64)
- PostgreSQL **13+**
- Optional (for notifications):
  - `STATUS_UPDATE_BOT_TOKEN`
  - `STATUS_UPDATE_CHANNEL_ID`
  - `STATUS_UPDATE_TEST_CHANNEL_ID` (used when outbox source is `test`)
- Optional (for authenticated Bitpanda endpoints):
  - `BITPANDA_ACCESS_TOKEN`
  - `BITPANDA_API_KEY` (Broker/Public API key with the `Read` scope)
  - `FUSION_API_KEY` (Fusion key with the `Read` scope)

## Setup

Run these commands from `backend/`. For local integration use a disposable PostgreSQL database; the mocked tests don't need a database or credentials.

1. Install the dependencies in separate environments:

   ```bash
   # API: CPython 3.12 on Linux x86-64
   python3.12 -m venv .venv/api
   .venv/api/bin/python -m pip install --only-binary=:all: --require-hashes -r requirements-api.lock

   # Fetcher and notifier
   python3.12 -m venv .venv/workers
   .venv/workers/bin/python -m pip install -r requirements.txt
   ```

2. Copy [`.env.example`](.env.example) to `.env` and set your development database connection. The app loads `backend/.env`; already-exported variables take precedence. Never copy production credentials into a development checkout.
3. For local worker runs, set `notifications.enabled: false` in `config.yaml` and disable jobs that require credentials you haven't configured.

## Run

Run each service separately from `backend/` with `PYTHONPATH=src` so sibling imports resolve. For frontend integration, the API can run on its own.

```bash
# API
PYTHONPATH=src .venv/api/bin/python -m uvicorn api:app --host 127.0.0.1 --port 8001

# Fetcher
PYTHONPATH=src .venv/workers/bin/python src/fetcher.py

# Notifier (polls the outbox every 60s by default when enabled)
PYTHONPATH=src .venv/workers/bin/python src/notifier.py
```

## Validation and deployment

Follow [CONTRIBUTING.md](../CONTRIBUTING.md) to run the tests in both dependency environments. The suite also checks Statuspage event rollback and retry against a disposable PostgreSQL database in CI. To run those tests locally, set `TEST_DATABASE_DSN` to a disposable database where the test user can create a schema, then run `PYTHONPATH=src python -m pytest -q tests/test_statuspage_event_transactions.py`. These tests skip when the DSN is unset. API startup can create or change tables: do not use a production DB to verify that a candidate starts. For live smoke checks, use existing read-only API endpoints; do not send real webhooks or notifications.

Deploy the API and workers independently and use a new versioned environment for dependency changes. Do not update a running service's environment in place. Keep the API bound to `127.0.0.1:8001` when serving it through the VPS reverse proxy.

## Subscribe to official Bitpanda status webhooks

For a self-hosted backend, register a webhook subscription manually. The API accepts incoming events but does not subscribe for you.

1. Set `WEBHOOK_TOKEN` to a long random secret in the API environment, and set `STATUSPAGE_PAGE_ID` to the `page.id` from the [official Statuspage API](https://status.bitpanda.com/api/v2/status.json).
2. Make `POST /api/webhook/{WEBHOOK_TOKEN}` reachable over HTTPS through your reverse proxy. Use your own backend host and substitute the actual token for `{WEBHOOK_TOKEN}`. Keep the full URL private: the path contains the secret.
3. Open the [official Bitpanda status page](https://status.bitpanda.com/), select **Subscribe to Updates → Webhook**, enter your public HTTPS webhook URL and a contact email, then select **Subscribe To Notifications**.

Without a subscription, [incident reconciliation](#statuspage-incident-reconciliation) can still catch missed incident status changes when enabled, but it does not pick up standalone component status changes.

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

Validation in the worker development environment: `PYTHONPATH=src python -m pytest -q tests/test_fetcher_statuspage.py` (mocked database and HTTP; no live notifications).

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
