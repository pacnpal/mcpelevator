# Giftful desktop setup

Run the gateway under the OS account that will own the Giftful session, with access to its desktop browser and unlocked credential vault. The pinned upstream requires Node 20 or later.

1. Copy `desktop.json` to `<data_dir>/plugins/giftful/desktop.json`. Review and approve the digest and `setup.execute` grant in Settings → Plugins.
2. As the owner with local-runner permission, create a disabled command Server using the manifest's repository URL and full commit. Set the post-clone script to `npm ci && npm run build` and the launch command to `node dist/index.js`.
3. On Server detail, build the pinned checkout. Sign in using the browser on the serving machine, verify the account, then start the Server. Use Disconnect to end access.

The Python SDK exports the manifest type as `mcpe_recipe.setup.SetupProvider`. The TypeScript package exports `SetupProvider`. The host runs the listed argument vectors in the Server checkout. Structured verification returns boolean `authenticated` and `validated` fields. Mark providers whose credentials expire with their process as `storage: "memory"`; sign-in for those providers must happen in the serving process.
