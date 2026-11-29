#!/bin/sh
# Container entrypoint: optionally install extra Debian packages (MCPE_APT_PACKAGES,
# space-separated) before handing off to the CMD, for MCP servers that need tools
# beyond the baked-in toolchain (see the Dockerfile's build-tools layer).
#
# Runs BEFORE uvicorn so the tools exist before the supervisor starts any server.
# Failure is non-fatal: a typo'd package or an offline mirror must not brick the
# control plane — the affected servers fail with visible per-server errors instead.
#
# Idempotency: a marker in the container filesystem (NOT /data — the volume outlives
# a container recreate while installed packages do not) records the installed list,
# so a plain restart skips the 10-60s apt round-trip; a recreate or a changed list
# reinstalls.
# -f: the unquoted $MCPE_APT_PACKAGES expansions below rely on word splitting only —
# disable pathname expansion so a glob character in a (typo'd) package name can never
# match files in the cwd.
set -uf

MARKER=/var/lib/mcpelevator/.apt-packages-installed

if [ -n "${MCPE_APT_PACKAGES:-}" ]; then
    # shellcheck disable=SC2086  # word-splitting the space-separated list is intended
    want="$(printf '%s\n' ${MCPE_APT_PACKAGES} | sort -u | tr '\n' ' ')"
    if [ -f "$MARKER" ] && [ "$(cat "$MARKER")" = "$want" ]; then
        echo "[mcpelevator] MCPE_APT_PACKAGES already installed (${want}) — skipping"
    else
        echo "[mcpelevator] installing MCPE_APT_PACKAGES: ${want}"
        # /var/lib/apt/lists/* is purged at image build, so update first.
        # shellcheck disable=SC2086
        if apt-get update -qq \
            && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends ${MCPE_APT_PACKAGES}; then
            mkdir -p "$(dirname "$MARKER")"
            printf '%s' "$want" > "$MARKER"
            rm -rf /var/lib/apt/lists/*
            echo "[mcpelevator] MCPE_APT_PACKAGES installed"
        else
            echo "[mcpelevator] WARNING: MCPE_APT_PACKAGES install FAILED (check package names / network)." >&2
            echo "[mcpelevator] WARNING: continuing startup — servers needing these tools will fail to build." >&2
        fi
    fi
fi

# A standard container has no login session to unlock Secret Service. Share one
# Unix session bus with setup and serving processes; keep the keyring on /data.
start_account_vault() (
    set -e
    umask 077
    vault=${MCPE_DATA_DIR:-/data}/account-vault
    mkdir -p "$vault"
    if [ ! -f "$vault/unlock" ]; then
        fresh=$(mktemp "$vault/.unlock.XXXXXX")
        trap 'rm -f "$fresh"' EXIT
        openssl rand -hex 32 > "$fresh"
        # Publish only a complete key, including when containers start together.
        ln "$fresh" "$vault/unlock" || test -f "$vault/unlock"
    fi
    runtime=$(mktemp -d "${TMPDIR:-/tmp}/mcpe-vault.XXXXXX")
    # Keep control-plane credentials out of these long-lived processes.
    bus=$(env -i PATH="$PATH" HOME="$vault" XDG_DATA_HOME="$vault" XDG_RUNTIME_DIR="$runtime" \
        dbus-daemon --session --fork --print-address=1 --address="unix:path=$runtime/bus")
    env -i PATH="$PATH" HOME="$vault" XDG_DATA_HOME="$vault" XDG_RUNTIME_DIR="$runtime" \
        DBUS_SESSION_BUS_ADDRESS="$bus" gnome-keyring-daemon --daemonize --unlock --components=secrets \
        < "$vault/unlock" > /dev/null
    printf '%s' "$bus"
)
if [ -z "${DBUS_SESSION_BUS_ADDRESS:-}" ]; then
    account_bus=$(start_account_vault)
    if [ -n "$account_bus" ]; then
        export DBUS_SESSION_BUS_ADDRESS="$account_bus"
    else
        echo "[mcpelevator] Account vault unavailable. Check access to the data directory." >&2
    fi
fi

exec "$@"
