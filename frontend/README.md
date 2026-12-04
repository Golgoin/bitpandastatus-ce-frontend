# Bitpanda Status — Community Edition

The Next.js dashboard for Bitpanda Status Community Edition. See the [monorepo overview](../README.md) and [Python backend](../backend/README.md).

> This project is **not affiliated with Bitpanda**.

**Live site:** [bitpandastatus.info](https://bitpandastatus.info)

## What It Does
- Shows grouped asset status tables (buy/sell/withdraw/deposit).
- Displays capability flags (stakeable %, fusion, limit order, margin).
- Highlights maintenance/new assets in the asset list.
- Surfaces component update history with pinned active incidents.
- Supports search and filters with URL-synced state for easy sharing.
- Opens a per-asset details modal from the table with deep-linkable state (`?details=<symbol>`), back-button close support, and keyboard focus trapping.
- Supports symbol alias links via `/<symbol>` (redirects to `/?details=<symbol>`).
- Shows available networks per asset (operational/deposit/withdraw flags + thresholds/fees).
- Provides SSR metadata and JSON-LD for crawlability.

## Stack
- Next.js (App Router), React, and TypeScript
- Tailwind CSS and FontAwesome icons

See [package.json](package.json) and [package-lock.json](package-lock.json) for dependency versions.

## Architecture (Current)
### Server Side
- `app/page.tsx`
  - `dynamic = 'force-dynamic'`
  - `generateMetadata()`
  - server fetch (`getAssetData()`)
  - server-side `applyUpdatePinning(...)`
  - page JSON-LD
- `app/[symbol]/page.tsx`
  - symbol-alias route
  - validates symbol and redirects to `/?details=<symbol>`
  - preserves other existing query params
- `app/layout.tsx`
  - root metadata
  - organization JSON-LD
  - optional Plausible analytics
  - optional `CoffeePopup`

### Client Side
- `app/BitpandaStatusClient.tsx` (interactive shell + modal state + `details` URL sync)
- `components/status/`
  - `SearchAndFilters.tsx`
  - `UpdatesSection.tsx`
  - `AssetGroupsSection.tsx`
  - `AssetDetailsModal.tsx`
  - `StatusRenderer.tsx`
- `features/status/hooks/`
  - `useStatusUrlState.ts` (search/filter URL sync while preserving non-filter params like `details`)
  - `useStatusData.ts`
- `features/status/types.ts`

### Shared Logic
- `lib/api.ts` — fetch + normalize + in-memory cache (60s), including per-asset networks normalization
- `lib/contracts.ts` — server/client handoff types
- `lib/status.ts` — status formatting/token helpers

## Data Sources
Configured in `lib/api.ts`:
1. Community API (`/api/settings`, `/api/updates`) via:
   - `STATUS_API_BASE_URL`
   - optional `STATUS_API_SETTINGS_URL`
   - optional `STATUS_API_UPDATES_URL`
   - optional `STATUS_API_UPDATES_LIMIT` (defaults to `1000`)
   - network data is embedded per asset in `/api/settings`; the asset details show the default network and withdrawal caps per transaction and over 24 hours. Zero caps are shown as “No limit”; missing caps are not configured.
2. Optional Bitpanda new-assets endpoint (`BITPANDA_NEW_ASSETS_URL`). If it fails or times out, the dashboard still shows assets and updates, without “New” badges.

The server keeps one normalized snapshot per process for 60 seconds and shares a refresh across concurrent requests. If a core feed fails, the page labels the last good snapshot as stale until it recovers or the snapshot reaches 15 minutes of age. Without a usable snapshot, the page shows a load error. After a failed refresh, the server waits at least 10 seconds before trying again.

Defaults:
- `STATUS_API_BASE_URL=https://bitpandastatus.info`
- `BITPANDA_NEW_ASSETS_URL=https://api.bitpanda.com/v1/prices/assets/new`

## Configuration
Copy [`.env.example`](.env.example) to `.env.local`. The app uses the hosted status API by default. To use a [local backend](../backend/README.md#run), set `STATUS_API_BASE_URL=http://127.0.0.1:8001`.

```bash
# API Endpoints
STATUS_API_BASE_URL=https://bitpandastatus.info
BITPANDA_NEW_ASSETS_URL=https://api.bitpanda.com/v1/prices/assets/new

# Optional: Override specific API endpoints
# STATUS_API_SETTINGS_URL=https://bitpandastatus.info/api/settings
# STATUS_API_UPDATES_URL=https://bitpandastatus.info/api/updates
# STATUS_API_UPDATES_LIMIT=1000

# Analytics (Plausible)
NEXT_PUBLIC_PLAUSIBLE_ENABLED=false
NEXT_PUBLIC_PLAUSIBLE_DOMAIN=your-domain.com
NEXT_PUBLIC_PLAUSIBLE_SRC=https://plausible.io/js/script.js

# UI Toggles & Donations
NEXT_PUBLIC_COFFEE_ENABLED=false
NEXT_PUBLIC_COFFEE_URL=https://coff.ee/your-handle
NEXT_PUBLIC_CRYPTO_ADDRESS=your-crypto-address

# Branding & SEO
NEXT_PUBLIC_BASE_URL=https://your-site.com
NEXT_PUBLIC_SITE_NAME=Bitpanda Status - Community Edition
NEXT_PUBLIC_SOCIAL_X_URL=https://x.com/your-handle
NEXT_PUBLIC_SOCIAL_X_HANDLE=@your-handle
```

Runtime config in `next.config.ts`:
- React Compiler enabled
- `next/image` allowed remote host: `cdn.bitpanda.com` (network logos)

## Local Development
Run the commands below from `frontend/` (Node 24).
```bash
npm ci --include=dev
npm run dev
```

App runs on **http://localhost:3002**.

## Forking this Project
This project is designed to be easily forkable. To get started:
1. **Fork** the repository on GitHub.
2. **Clone** your fork locally.
3. **Configure** your environment:
   - Copy `.env.example` to `.env.local`.
   - Update `NEXT_PUBLIC_BASE_URL` to your deployment URL.
   - Set `NEXT_PUBLIC_SITE_NAME` and social links to your own.
   - (Optional) Enable/Disable features like Plausible or the Donation popup.
4. **Deploy**: Set the frontend build context to `frontend/`, not the repository root. Set up the [backend](../backend/README.md) separately if you want to run your own API.

## Scripts
- `npm run dev` — start dev server (`:3002`)
- `npm run lint` — run ESLint
- `npm run build` — create a production build
- `npm run start` — run production server (`:3002`)
- `npm test` — run the data-loading fixture tests
- `npm run verify` — run lint, tests, and build (recommended before pushing/deploying)

## Project Conventions (Important)
- Keep `/` dynamic SSR (`force-dynamic`) and `generateMetadata()` on the server route (`app/page.tsx`).
- Keep server-side update pinning in `app/page.tsx` before rendering client UI.
- Keep URL query parameter keys stable:
  - filters/search: `search`, `maintenance`, `tradeOnly`, `fullyIntegrated`, `stakeable`, `newAssets`, `fusion`, `limitOrder`, `margin`
  - asset modal deep-link: `details`
- Keep `app/[symbol]/page.tsx` behavior as a symbol alias redirect to `/?details=<symbol>`.
- Do not replace primary server data fetch with client-side fetch.

## SSR/SEO Guardrails
This repository keeps a single guardrail contract doc for route-level SSR/SEO behavior:
- `docs/architecture-guardrails.md`

[CI](../.github/workflows/verify.yml) runs lint, fixture tests, and a production build on pull requests and pushes to `main`.

## Deployment

For a self-hosted deployment behind a reverse proxy, build from `frontend/` with Node 24:

```bash
npm ci --include=dev
npm run build
npm start -- --hostname 127.0.0.1
```

Use a reverse proxy for TLS and public routing. Preserve the frontend's loopback listener on port 3002 and route backend endpoints to the API's separate listener on port 8001. Prepare and verify builds in a new release directory; don't install dependencies or overwrite `.next` in a running release.

## Project Structure
- `app/` — App Router route files (`/`, `/[symbol]`) + client shell + robots + sitemap
- `components/` — shared UI and status section components (including `AssetDetailsModal`)
- `features/` — feature-scoped hooks/types (`status/*`)
- `lib/` — API + shared contracts/helpers
- `docs/` — architecture and SSR/SEO guardrail contract
- `public/` — static assets

## Contributing
See [CONTRIBUTING.md](../CONTRIBUTING.md).

## License
[MIT](../LICENSE)
