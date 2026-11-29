# Giftful desktop setup

Run the gateway under the OS account that will own the Giftful session, with access to its desktop browser and unlocked credential vault. The pinned upstream requires Node 20 or later.

1. Copy `desktop.json` to `<data_dir>/plugins/giftful/desktop.json`. Review and approve the digest and `setup.execute` grant in Settings → Plugins.
2. As the owner with local-runner permission, create a disabled command Server using the manifest's repository URL and full commit. Set the post-clone script to `npm ci && npm run build` and the launch command to `node dist/index.js`.
3. On Server detail, build the pinned checkout. Sign in using the browser on the serving machine, verify the account, then start the Server. Use Disconnect to end access.

The Python SDK exports the manifest type as `mcpe_recipe.setup.SetupProvider`. The TypeScript package exports `SetupProvider`. The host runs the listed argument vectors in the Server checkout. Structured verification returns boolean `authenticated` and `validated` fields. Mark providers whose credentials expire with their process as `storage: "memory"`; sign-in for those providers must happen in the serving process.

### Standard Docker and Unraid image

After building the approved Server, choose **Sign in here** on Server detail. Click in the displayed browser and type your credentials. Reopen the same Server within ten minutes to reconnect. **Cancel sign-in** closes the browser. After sign-in, choose **Verify account** and **Start Server**.

The bundled Chromium uses a temporary display accessible through the authenticated dashboard. Only the dashboard port needs publishing. The viewer accepts clicks and individual keys and keeps no recording. The image's Chromium policy blocks file selection, downloads, clipboard APIs and screen sharing.

The container starts a private Secret Service session for setup and serving processes when no session bus is supplied. Keep the data volume private. Its `account-vault/` directory contains the encrypted keyring and its mode-0600 unlock key, which lets the serving OS account open the same keyring after a container restart.
