# Giftful desktop setup

Run the gateway under the OS account that will own the Giftful session, with access to its desktop browser and unlocked credential vault. The pinned upstream requires Node 20 or later.

On a default local installation, generate an admin control token in **Access → Tokens**.
In **Access → Users**, create a named user with local-runner permission and issue that user a login token.
In **Instance → Network**, set **Control-plane auth** to **Always**. For an existing unowned Server,
use the admin credential to select the named user in Edit Server. Sign in with the named user’s
login token before building or connecting the account.

1. Copy `desktop.json` to `<data_dir>/plugins/giftful/desktop.json`. Review and approve the digest and `setup.execute` grant in Instance → Plugins.
2. As the owner with local-runner permission, create a disabled command Server using the manifest's repository URL and full commit. Set the post-clone script to `npm ci && npm run build` and the launch command to `node dist/index.js`.
3. On Server detail, build the pinned checkout. Sign in using the browser on the serving machine, verify the account, then start the Server. Use Disconnect to end access.

The Python SDK exports the manifest type as `mcpe_recipe.setup.SetupProvider`. The TypeScript package exports `SetupProvider`. The host runs the listed argument vectors in the Server checkout. Structured verification returns boolean `authenticated` and `validated` fields. Mark providers whose credentials expire with their process as `storage: "memory"`; sign-in for those providers must happen in the serving process.

### Reading a Verify result

**Check connection** leaves account readiness unchecked. Choose **Verify account** to check the approved serving profile. The result shows the time the gateway observed the account status, a fingerprint of the serving hostname and the owner-bound setup profile reference. You can compare the profile reference with the profile under Account setup.

When you verify from Connection diagnosis, **Download report** includes the original connection time in `checked_at`. The later account check appears under `readiness.observation` with `observed_at`, `machine_ref` and `profile_ref`. Running Check connection again starts a fresh report. [Ref #335](https://github.com/pacnpal/mcpelevator/issues/335)

### Standard Docker and Unraid image

After building the approved Server, choose **Sign in here** on Server detail. Click in the displayed browser and type your credentials. Reopen the same Server within ten minutes to reconnect. **Cancel sign-in** closes the browser. After sign-in, choose **Verify account** and **Start Server**.

The bundled Chromium uses a temporary display accessible through the authenticated dashboard. Only the dashboard port needs publishing. The viewer accepts clicks and individual keys and keeps no recording. The image's Chromium policy blocks file selection, downloads, clipboard APIs and screen sharing.

The container starts a private Secret Service session for setup and serving processes when no session bus is supplied. Keep the data volume private. Its `account-vault/` directory contains the encrypted keyring and its mode-0600 unlock key, which lets the serving OS account open the same keyring after a container restart.

### Reading a signed-in account

While signed in as the named owner, open Tokens and mint a token scoped to this Server. Older tokens issued without a user identity cannot authorize personal reads, even when scoped to this Server. Use it as the bearer credential for direct MCP reads. When a route already requires a separate credential, keep that credential in `Authorization` and send the personal Server token in `X-MCPE-Owner-Token`. A group request uses the group's usual credential plus the token for the personal member being read.

Transferring a built account Server ends active sign-in, stops the serving process and logs out of the old local profile before assigning the Server. The new owner receives a stopped Server with a fresh profile and must sign in. Local disconnect leaves upstream session revocation unconfirmed.
