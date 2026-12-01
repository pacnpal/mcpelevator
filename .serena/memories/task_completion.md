# Verification

- Backend changes. On a fresh checkout, install the SDK test compiler with `(cd frontend && npm ci --include=dev --ignore-scripts)` or use the full frontend install below. Then run `(cd backend && uv sync --extra dev --locked && uv run pytest -q)`. Once set up, `make test` runs the backend suite. For a focused run, pass the relevant `tests/test_*.py` path to pytest from `backend/`.
- Frontend changes. Run `(cd frontend && npm ci && npm run check && npm run test && npm run build)`. Use the npm test script to preserve the suite's timezone. These commands match the frontend job in `.github/workflows/ci.yml`.
- SDK package or compatibility changes. `bash backend/sdk/tests/author-cli.sh` exercises the installed CLIs. `bash backend/sdk/tests/external.sh` tests the wheel and npm tarball from an external project. See `backend/sdk/README.md` for offline cache prerequisites.
- The shared backend fixtures set a temporary data directory before importing application modules. An explicit `MCPE_DATA_DIR` overrides that default, so run local tests with the variable unset or pointing to disposable data.
