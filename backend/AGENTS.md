# Backend agent instructions

Scope: `backend/`. Read the [repo-wide instructions](../AGENTS.md) too. See the [backend README](README.md) for setup, API endpoints, and runtime configuration.

- `src/api.py` serves FastAPI reads and deduplicated webhook ingestion. `src/fetcher.py` polls upstream HTTP endpoints (including Fusion active pairs), writes changes, and queues notifications; `src/notifier.py` delivers queued notifications. Reuse `Database` methods and existing loggers, and avoid blocking async network paths.
- Run commands from `backend/` with `PYTHONPATH=src` for direct sibling imports. `src/config.py` loads `backend/.env`; `config.yaml` is resolved from the working directory.
- Preserve webhook deduplication, grouped updates, and outbox delivery behavior. Keep `/api/settings` sparse: false/zero fields are generally omitted, but an explicit zero withdrawal cap means “no limit” and must be preserved. Review the frontend consumers when changing response fields.
- `Database.initialize()` creates/checks tables and can make schema changes; there is no separate migration runner. Do not start services as a smoke test against production. Use mocked webhook, outbox, and DB coverage by default. If a live smoke check is needed, use existing read-only API endpoints; never send a real webhook or test notification as routine validation.
- Keep separate Python 3.12 environments for the API (`requirements-api.lock`) and workers (`requirements.txt`). Never upgrade dependencies in a running service's environment.

## Checks

From `backend/`, install `requirements-dev.txt` in the selected runtime's development environment, then run `python -m pip check` and `PYTHONPATH=src python -m pytest -q`. Run the suite in both environments for shared backend changes. Tests need no live DB, Bitpanda credentials, or Telegram credentials. For manual integration tests, use a disposable database and keep notifications disabled.
