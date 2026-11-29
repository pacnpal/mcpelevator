# Standard-image personal account qualification

The fixture installs the approved Giftful provider at commit `9f689754a308b6050c208efbea4ebfa18432c090` through the control API. It builds the checkout with its lockfile. A rendered dashboard drives Chromium and the pinned Giftful CLI. The browser sign-in page and Giftful GraphQL responses use two synthetic accounts with distinct lists. The serving processes use the standard image's actual system vault.

## Reproduce

Build the standard Dockerfile from the repository root. Use a disposable image and data volume. The tests start a loopback gateway inside the container and need no published ports.

```sh
docker build -t mcpe-personal-qualification .
docker run --rm --shm-size=256m mcpe-personal-qualification \
  python tests/account_setup_fixtures/viewer_smoke.py
docker run --rm --shm-size=256m mcpe-personal-qualification \
  xvfb-run -a python tests/account_setup_fixtures/viewer_smoke.py --desktop
docker run --rm --shm-size=256m mcpe-personal-qualification \
  python tests/account_setup_fixtures/viewer_smoke.py --viewer-expiry
```

The headless path opens **Sign in here** and reloads the dashboard to reconnect to the same private viewer. The desktop path chooses **Sign in** with an attached Linux X display. Both drive the pinned upstream browser sign-in. The expiry check shortens the timeout to eight seconds in its test gateway. The browser fault hides candidate executables from the CLI, and the vault fault supplies a missing Secret Service socket. Both faults are scoped to the disposable fixture.

## Acceptance checks

| Behavior | Observation required to pass |
| --- | --- |
| Install, sign-in, verify and restart | The approved checkout is at the exact pin. The owner signs in and verifies. A stock FastMCP client reads the expected lists before and after the Server gets a new PID. |
| Direct and grouped reads | The same named-owner Server token authorizes the direct route and supplies the personal member proof on the group route. The group additionally uses its scoped group token. |
| Standalone Disconnect | The original owner disconnects and starts a new serving process without signing in. The same direct and group calls reach Giftful and return its login-required error. The second owner still reads their own list through both routes. |
| Transfer | After a fresh sign-in, the admin assigns the Server to the second owner. It arrives stopped and the new profile requires sign-in. A fresh process and new owner's scoped token still receive the Giftful login-required error on both routes. The second owner's original Server keeps serving their list. |
| Diagnosis | Passive diagnostics report built and account unchecked without making a provider request. Explicit verification during the simulated provider outage reports inconclusive. Once the outage ends, verification succeeds using the existing local session. |
| Viewer lifecycle and failures | Cancel retires the attempt and removes the X socket. Expiry removes the frame, refuses input and removes the X socket. Browser and vault faults surface distinct remedies. |

## Observed run

On November 29, 2026, headless browser sign-in and reconnect, attached Linux desktop browser sign-in, and the viewer expiry check passed in separate containers on the same standard image. Both sign-in runs exercised the two-owner lifecycle through stock FastMCP HTTP clients. The headless run also verified cancellation and the browser and vault remedies.

The build used MCP Elevator `0.0.0-dev` from `414ca6ff7c78aaa662359ec7fab86430d4f17d04` plus the #378 changes. The image ID was `sha256:2dffb6a3758337e1d43b90f3a871e88b3ca45b65fd63d8b32faa40e22e4b25ec`. The deployment used Debian 12 Linux arm64 and Docker Engine 29.10.1. The qualification recorded Chromium 156.0.8078.114, Node 26.13.1 and FastMCP 4.2.4.

The test uses local container requests and synthetic identities. Live Giftful credentials, password-terminal sign-in, physical desktop or Unraid hosts, and off-device ingress remain unqualified. A successful Disconnect establishes local logout. Off-device provider revocation remains unknown.
