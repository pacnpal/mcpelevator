"""Run setup actions as the serving OS identity, in the Server's pinned checkout."""

import asyncio
import hashlib
import os
import re
import signal
from dataclasses import dataclass
from pathlib import Path

from app import sealed
from app.config import get_settings, is_control_plane_env_var
from app.runners import build_spec, cache
from app.runners import repo as checkout
from fastapi import HTTPException


def profile_for(server):
    identity = f"{server.owner_id}:{server.owner_generation}:{server.id}"
    return "mcpe-" + hashlib.sha256(identity.encode()).hexdigest()[:32]


def profile_env(server, provider):
    env = {provider.profile_env: profile_for(server)}
    if provider.vault_env:
        env[provider.vault_env] = "system"
    return env


def profile_key(server):
    if server.account_profile_env:
        return server.account_profile_env
    if server.runner != "command":
        return None
    # Setups built before the persistent binding was introduced.
    for key, value in (server.env or {}).items():
        if key.endswith("_PROFILE"):
            if sealed.is_sealed(value):
                value = sealed.unseal(value)
            if value is None or re.fullmatch(r"mcpe-[0-9a-f]{32}", value):
                return key
    return None


@dataclass
class Desktop:
    root: Path
    env: dict[str, str]

    @classmethod
    def for_server(cls, server):
        spec = build_spec(server)
        data = get_settings().data_dir
        inherited = {
            k: v
            for k, v in os.environ.items()
            if not is_control_plane_env_var(k) and k not in checkout.FOREIGN_ENV
        }
        return cls(
            checkout.checkout_dir(data, server.id),
            {
                **inherited,
                **cache.cache_env(cache.cache_dir(data, server.id)),
                **spec.env,
            },
        )

    async def run(self, argv, *, directory=None, timeout=30):
        try:
            process = await asyncio.create_subprocess_exec(
                *argv,
                cwd=directory or self.root,
                env=self.env,
                start_new_session=True,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except OSError:
            raise HTTPException(
                409,
                "Build the pinned checkout and check the executable on the serving machine.",
            ) from None

        async def tail(stream):
            result = b""
            while chunk := await stream.read(8192):
                result = (result + chunk)[-8192:]
            return result.decode(errors="replace")

        try:
            async with asyncio.timeout(timeout):
                out, err, code = await asyncio.gather(
                    tail(process.stdout), tail(process.stderr), process.wait()
                )
            return code, out, err
        except (TimeoutError, asyncio.CancelledError) as exc:
            # Descendants may still own the streams even if the CLI already exited.
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            await process.wait()
            if isinstance(exc, TimeoutError):
                raise HTTPException(
                    408, "Setup timed out on the serving machine."
                ) from None
            raise

    def profile_matches(self, server, provider):
        return all(
            key in (server.env or {}) and self.env.get(key) == value
            for key, value in profile_env(server, provider).items()
        )

    def built(self, server, provider):
        stamp = checkout.stamp_path(get_settings().data_dir, server.id)
        expected = (
            " ".join(
                (
                    provider.repo_ref,
                    checkout.build_script_hash(provider.build),
                    self.env.get("XDG_CACHE_HOME", ""),
                    self.env.get("PLAYWRIGHT_BROWSERS_PATH", ""),
                )
            )
            + "\n"
        )
        expected = expected.encode()
        try:
            with stamp.open("rb") as stream:
                return stream.read(len(expected) + 1) == expected
        except OSError:
            return False

    async def build(self, server, provider):
        self.root.parent.mkdir(parents=True, exist_ok=True)
        script = checkout.checkout_script(
            provider.repo_url,
            provider.repo_ref,
            provider.build,
            self.root,
            checkout.stamp_path(get_settings().data_dir, server.id),
            expected_commit=provider.repo_ref,
        )
        code, _, _ = await self.run(
            ["/bin/sh", "-ec", script],
            directory=self.root.parent,
            timeout=server.repo_build_timeout_s or get_settings().repo_build_timeout_s,
        )
        if code:
            raise HTTPException(409, "The pinned checkout or its build failed.")
