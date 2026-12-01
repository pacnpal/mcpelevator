# Toolchain

- The control plane runs on Python 3.11+ with FastAPI, uvicorn, SQLModel/SQLite and Pydantic settings. The bridge uses FastMCP 4 and the MCP SDK. Keep the FastMCP major bound in `backend/pyproject.toml` in mind when changing bridge client internals.
- `uv` resolves the backend environment from `backend/uv.lock`. Pytest and pytest-asyncio are in the `dev` extra. Pytest discovers `backend/tests/` with asyncio mode set to `auto`.
- The UI uses Svelte 5, SvelteKit 3, strict TypeScript, Tailwind and Vite. npm installs from `frontend/package-lock.json`. Vitest runs in jsdom. `frontend/vite.config.ts` configures both Vite and SvelteKit.
- The SDK publishes a Python wheel and an npm tarball from `backend/sdk/`. Backend CI also installs the frontend's locked TypeScript compiler for the SDK contract tests. See `.github/workflows/ci.yml` for the CI runtime versions.
