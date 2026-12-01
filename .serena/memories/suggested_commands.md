# Local commands

Run Make targets from the repository root. Use two terminals for local development.

- `make dev-backend` starts `app.main:app` with reload at `127.0.0.1:8080`.
- Install frontend dependencies once with `(cd frontend && npm ci)`, then use `make dev-frontend` for HMR at `localhost:5173`. Vite proxies `/api` and `/s/` to the backend.
- `make build` installs locked frontend dependencies and builds the SPA into `frontend/build/`. `make docker` builds and starts the integrated container with Compose.
- `make lock` refreshes `backend/uv.lock` after changing backend dependencies.
- See `mem:task_completion` for CI-equivalent checks. Run `serena memories check` from the worktree root after editing memory references.
