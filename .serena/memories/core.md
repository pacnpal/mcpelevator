# mcpelevator

mcpelevator turns a saved Server definition into an authenticated Streamable HTTP endpoint. The control plane, per-Server bridges and browser dashboard ship in one container. SQLite holds desired state. The supervisor owns running processes and reconciles them after a restart.

- Follow a request from FastAPI through authorization, reconciliation, runners and group aggregation in `mem:backend/core`.
- Find the dashboard shell, typed API client and shared operator controls in `mem:frontend/core`.
- For plugin manifests, worker execution or the Python and npm authoring packages, read `mem:sdk/core`.
- Check build tools and dependency boundaries in `mem:tech_stack`. Use `mem:suggested_commands` to start the development servers and `mem:task_completion` to reproduce the relevant CI checks.
- Read `mem:conventions` for extension points, naming, versioning and generated artifacts. The repository's `AGENTS.md` contains contributor instructions, `GLOSSARY.md` defines domain terms and `docs/adr/` records design decisions.
