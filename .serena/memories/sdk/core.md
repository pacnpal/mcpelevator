# Plugin SDK and host

- `backend/sdk/` is an independently installable authoring SDK. The Python CLI enters at `mcpe_recipe/cli.py`, the npm CLI at `cli.mjs`. Both ship a `mcpe-recipe` command and use the descriptor in `mcpe_recipe/contract.json`. Preserve compatible generated manifests and bindings across both packages.
- `backend/app/plugins/` implements the host side. Start with `recipes.py` for client connection recipes, `blueprints.py` and `worker.py` for executable contributions, or `publication.py` for plugin publication. The gateway associates installed contributions with an approved digest.
- `backend/sdk/examples/` contains author projects and fixtures. `backend/sdk/COMPATIBILITY.md` describes contract evolution and `CONTROLLERS.md` covers managed ingress. Use `mem:task_completion` for installed-package verification.
