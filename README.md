# Bitpanda Status — Community Edition

An independent community project, not affiliated with Bitpanda. The [Next.js frontend](frontend/README.md) renders status and asset information. The [Python backend](backend/README.md) polls upstream data, stores changes in PostgreSQL, serves an HTTP API and delivers notifications via a separate outbox worker.

| Component | Working directory | Local development |
|---|---|---|
| Dashboard | `frontend/` | Node 24: `npm ci --include=dev`, then `npm run dev` (port 3002) |
| API, fetcher, notifier | `backend/` | Python 3.12: see [backend setup](backend/README.md#setup) for separate runtime dependencies and database configuration |

The dashboard can use the hosted API on its own. For local integration point its server-side `STATUS_API_BASE_URL` at your local API. Keep frontend and backend env files separate; never put private keys in browser-visible variables or files under `frontend/public/`.

Each service deploys independently. Set the build context and working directory to the corresponding subdirectory, not the repository root. This layout does not change public URLs or database schema. Never run a second fetcher or notifier against a live database for testing.

[Contributing and checks](CONTRIBUTING.md) · [MIT License](LICENSE)
