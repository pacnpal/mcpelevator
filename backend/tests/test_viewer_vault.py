"""Exercise the shipped container entrypoint as an operator running a command."""

import os
import subprocess
from pathlib import Path


def test_serving_commands_share_the_image_vault_on_restart(tmp_path):
    tools = tmp_path / "bin"
    tools.mkdir()
    for name, body in {
        "dbus-daemon": "echo unix:path=/synthetic-session",
        # Opaque fingerprint stands in for the OS vault unlocking on the same key.
        "gnome-keyring-daemon": 'cksum > "$XDG_DATA_HOME/fingerprint"',
    }.items():
        executable = tools / name
        executable.write_text("#!/bin/sh\n" + body + "\n")
        executable.chmod(0o755)
    env = {
        "MCPE_DATA_DIR": str(tmp_path / "data"),
        "PATH": f"{tools}:{os.environ['PATH']}",
        "HOME": str(tmp_path),
        "TMPDIR": str(tmp_path),
    }
    entrypoint = Path(__file__).parents[2] / "scripts/docker-entrypoint.sh"
    command = [
        "sh",
        str(entrypoint),
        "sh",
        "-ec",
        (
            'test "$DBUS_SESSION_BUS_ADDRESS" = unix:path=/synthetic-session && '
            'cat "$MCPE_DATA_DIR/account-vault/fingerprint"'
        ),
    ]
    first = subprocess.run(
        command, env=env, capture_output=True, text=True, check=False
    )
    assert first.returncode == 0, first.stderr
    assert first.stdout.strip()
    second = subprocess.run(
        command, env=env, capture_output=True, text=True, check=True
    )
    assert first.stdout == second.stdout
