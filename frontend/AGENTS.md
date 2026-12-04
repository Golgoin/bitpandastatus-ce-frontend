# Frontend agent instructions

Scope: `frontend/`. Read the [repo-wide instructions](../AGENTS.md) too. See the [frontend README](README.md) for setup and [architecture guardrails](docs/architecture-guardrails.md) for the SSR/SEO contract.

## Behavior to preserve

- Keep `app/page.tsx` dynamic SSR (`force-dynamic`). Keep `generateMetadata()`, the primary data fetch, and update pinning on the server. Preserve both the page and layout JSON-LD.
- Keep `app/[symbol]/page.tsx` as a validated alias redirect to `/?details=<symbol>`, preserving unrelated query parameters.
- Preserve the filter keys defined in `features/status/types.ts` and the separate `details` parameter. Opening asset details adds a history entry so Back closes it; closing must preserve unrelated parameters. Keep keyboard focus handling intact.
- Normalize API payloads in `lib/api.ts`, not in individual UI components. Preserve the normalized result's 60-second in-memory cache and the compact server-to-client asset transport in `lib/asset-transport.ts`.
- Treat `NEXT_PUBLIC_*` values as public. Keep credentials and other private configuration out of the browser bundle and `public/`.

## Checks

From `frontend/` with Node 24, run `npm ci --include=dev` and `npm run verify` (lint + production build). For SSR, filter, alias, or modal changes, also check initial HTML and browser navigation against disposable configuration. Use fixture responses for repeatable API-dependent checks.
