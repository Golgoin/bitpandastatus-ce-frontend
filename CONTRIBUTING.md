# Contributing

Branch from `main`, keep changes focused and request review from @Golgoin. For user-facing changes include screenshots or sample **synthetic** API responses. Never post credentials, raw webhook URLs or production records.

- **Frontend:** run `cd frontend && npm ci --include=dev && npm run verify` with Node 24. Follow the [SSR, SEO and URL guardrails](frontend/docs/architecture-guardrails.md).
- **Backend:** from `backend/`, use a fresh Python 3.12 environment per runtime. For the API (Linux x86-64) install `python -m pip install --only-binary=:all: --require-hashes -r requirements-api.lock`; for workers use `python -m pip install -r requirements.txt`. In each environment install `requirements-dev.txt` with pip, run `python -m pip check`, then run `PYTHONPATH=src python -m pytest -q`. Mocked tests need neither production credentials nor a running database.
- **Changes to API responses:** run both sets of checks; review consumers in `frontend/lib/api.ts`. Preserve sparse settings and backward compatibility unless intentionally versioned.
- Update the relevant app README and include verification results in the PR. Contributions are licensed under the [MIT License](LICENSE).
