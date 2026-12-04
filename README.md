# Bitpanda Status — Community Edition

An independent community project, not affiliated with Bitpanda. This monorepo contains the [Next.js dashboard](frontend/README.md) and the [Python backend](backend/README.md). The backend polls upstream data, stores changes in PostgreSQL, serves a FastAPI API, and delivers Telegram notifications through a separate outbox worker.

**Live site:** [bitpandastatus.info](https://bitpandastatus.info)

| Component | Working directory | Local development |
|---|---|---|
| Dashboard | `frontend/` | Node 24: `npm ci --include=dev`, then `npm run dev` (port 3002) |
| API, fetcher, notifier | `backend/` | Python 3.12: see [backend setup](backend/README.md#setup) for separate runtime dependencies and database configuration |

The dashboard can use the hosted API without a local backend. To run both locally, follow the backend setup and set `STATUS_API_BASE_URL=http://127.0.0.1:8001` in `frontend/.env.local`. Keep frontend and backend env files separate; never put private keys in browser-visible variables or files under `frontend/public/`.

Each service deploys independently. Set the build context and working directory to the corresponding subdirectory, not the repository root. Never run a second fetcher or notifier against a live database for testing.

If you self-host the backend, [subscribe to official Bitpanda status webhooks](backend/README.md#subscribe-to-official-bitpanda-status-webhooks) to receive incident and component changes as they happen.

[Contributing and checks](CONTRIBUTING.md) · [MIT License](LICENSE)
