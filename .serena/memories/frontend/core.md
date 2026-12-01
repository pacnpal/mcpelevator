# Browser dashboard

- `frontend/src/routes/+layout.ts` disables SSR and prerendering. `+layout.svelte` owns the shell, navigation, auth status and OAuth popup handoff. Route pages live in `frontend/src/routes/`, shared controls in `src/lib/components/`.
- `frontend/src/lib/api.ts` implements the typed same-origin API client, shared auth headers and `ApiError`. Use `src/lib/types.ts` for request and response shapes. Coordinate contract changes with the matching FastAPI router and schemas.
- Use Svelte 5 runes for state and props. The SvelteKit plugin in `frontend/vite.config.ts` forces runes and configures `adapter-static` with an `index.html` fallback. `frontend/package.json` maps `#lib/*` to `src/lib/*`.
- The shared `RestartButton.svelte` handles both Server and group restarts, pending state and operator feedback. Page and component behavior tests are colocated with the code and use `src/test-setup.ts`.
