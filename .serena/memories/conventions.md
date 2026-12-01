# Repository conventions

- Use the Server lifecycle terms in `GLOSSARY.md`. In Python, use the existing typed `app.*` modules, snake_case functions and PascalCase classes. Module docstrings in the service, runner and bridge code explain ownership boundaries. Put regression tests alongside the corresponding `backend/tests/test_*.py` module or frontend `*.test.ts` suite.
- Add runner builders through `backend/app/runners/base.py` and the registration imports in `runners/__init__.py`. Update the agent-facing tool descriptions in `app/control_mcp.py` and instructions in `app/runners/builtin.py` when launch fields or runners change.
- Add a catalog source by implementing the `Source` protocol and registering it in `backend/app/catalog/registry.py`. The mapping contract and test expectations are in `backend/app/catalog/README.md`.
- `MCPE_` deployment settings live in `backend/app/config.py`. Document configuration changes in the README configuration table. The deployed version comes from the release tag via `APP_VERSION` and `MCPE_VERSION`. A release requires an explicit user request.
- For screen additions or removals, update `shots.yml` and the README gallery. The Screenshots workflow generates `docs/screenshots/` PNGs after a push to main or a manual dispatch.
