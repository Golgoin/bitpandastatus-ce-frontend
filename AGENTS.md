# Bitpanda Status — Community Edition

This is an independent, community-run monorepo. The Next.js dashboard lives in `frontend/`; the Python API, fetcher, and notifier live in `backend/`. They deploy independently. Use the component directories as working directories.

- Read [frontend/AGENTS.md](frontend/AGENTS.md) before changing the dashboard, and [backend/AGENTS.md](backend/AGENTS.md) before changing the backend. For changes that span both, read both.
- Treat the API as a shared contract. If a response changes, review the consumers in `frontend/lib/api.ts` and run both check suites in [CONTRIBUTING.md](CONTRIBUTING.md).
- Use local fixtures, disposable databases, and separate development credentials. Do not copy production env files, log credentials or webhook URLs, or start a second worker against a live database.
- Keep source changes separate from deployments. Do not modify active release artifacts, environments, or services as part of normal development.
- Update the relevant component docs when changing setup commands, configuration, or public behavior.
