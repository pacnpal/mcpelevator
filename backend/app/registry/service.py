"""Desired-state CRUD for MCP servers.

Sits above the repo: generates identity (id/slug), computes the idempotency
``config_hash``, validates the runner, and owns the import/export of the standard
``mcpServers`` JSON shape. Never spawns processes — that's the reconciler's job.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import secrets
import shlex
import threading
from contextlib import contextmanager
from copy import deepcopy
from functools import lru_cache, wraps
from typing import Any, Optional
from urllib.parse import urlsplit

from sqlmodel import Session, select

from app import sealed
from app.account_setup.runtime import profile_key
from app.bridge.spec import BRIDGE_SPEC_MAX_BYTES, bridge_payload, oversize, serialize
from app.config import get_settings
from app.db import repo
from app.db.models import BUILTIN_RUNNER, RUNNERS, Server
from app.lifecycle.store import record_change
from app.registry import settings as runtime_settings
from app.runners import build_spec
from app.runners import remote as remote_runner
from app.runners.repo import normalize_repo
from app.runners.uvx import pin_insert_index
from app.runners.docker import (
    DOCKER_RUN_VALUE_FLAGS,
    is_forbidden_container_env,
    is_reserved_docker_env,
    run_args_error,
)
from app.runners.remote import canonical_transport
from app.util import config_hash, config_hash_tag, new_id, secret_file, slugify

logger = logging.getLogger(__name__)


def _launcher_basename(command: str) -> str:
    """Basename of a launcher path, splitting on BOTH separators regardless of platform.

    ``os.path.basename`` on POSIX leaves a Windows path (``C:\\…\\docker.exe``) intact, so a
    Claude-Desktop-on-Windows config would miss the launcher tables. Normalize both slashes."""
    return command.strip().replace("\\", "/").rsplit("/", 1)[-1].lower()


# --- remote (HTTP/SSE upstream) normalization ----------------------------------
# The transport vocabulary lives in one place (app.runners.remote); we canonicalize
# through it so the stored value is always canonical and config_hash (and therefore
# reconcile) is deterministic regardless of input spelling.
def _is_http_url(url: str) -> bool:
    """Whether ``url`` is a well-formed ``http(s)://`` URL with a host.

    Parse rather than prefix-match: reject schemeless, hostless (https://), or
    whitespace-bearing values that would only fail later when the bridge connects.
    urlsplit lowercases the scheme, so an uppercase HTTPS:// is accepted. Check
    hostname, not just netloc: "https://:443/mcp" has a truthy netloc (":443") but no
    host. Also validate the port — `parsed.port` raises ValueError on a malformed one."""
    parsed = urlsplit(url)
    try:
        parsed.port  # noqa: B018 — property access validates the port
    except ValueError:
        return False
    return (
        parsed.scheme in ("http", "https")
        and bool(parsed.hostname)
        and not any(c.isspace() for c in url)
    )


def normalize_remote(command: str, args: Optional[list[str]]) -> tuple[str, list[str]]:
    """Validate + canonicalize a remote server's (url, [transport]).

    ``command`` must be a well-formed ``http(s)://`` URL with a host; ``args[0]`` (if
    any) is the transport, defaulting to ``streamable-http``. Returns the canonical
    pair so the row — and its ``config_hash`` — is deterministic. Raises ``ValueError``
    on a malformed URL or unsupported transport.
    """
    url = (command or "").strip()
    if not _is_http_url(url):
        raise ValueError("a remote server's command must be an http(s):// URL with a host")
    transport = canonical_transport(args[0] if args else None)
    if transport is None:
        raise ValueError(
            f"remote transport must be one of {list(remote_runner.TRANSPORTS)} "
            f"(got {args[0]!r})"
        )
    return url, [transport]


def normalize_openapi(
    command: str, args: Optional[list[str]], document: str = ""
) -> tuple[str, list[str], str]:
    """Validate + canonicalize an openapi server's (document url, [base_url?], document).

    ``command`` is the OpenAPI document's ``http(s)://`` URL, or blank when ``document``
    holds the document itself (pasted or uploaded). ``args`` is empty (use the document's
    own ``servers`` entry) or a single base-URL override; a blank override collapses to
    ``[]`` so the stored shape — and ``config_hash`` — is deterministic. Only URLs are
    accepted for ``command``: a local path would let anyone allowed to add an openapi
    server (not a local runner) read files off the host through the bridge.

    A stored document is parsed here with the bridge's own rules, so a bad one is a 400
    rather than a failed start; it has no URL of its own, so a relative ``servers`` entry
    needs the base-URL override.
    """
    url = (command or "").strip()
    rest = [str(a).strip() for a in (args or []) if str(a).strip()]
    if len(rest) > 1:
        raise ValueError("an openapi server takes at most one argument: the API base URL")
    if rest and not _is_http_url(rest[0]):
        raise ValueError("an openapi server's base URL override must be an http(s):// URL with a host")
    if not (document or "").strip():
        if not _is_http_url(url):
            raise ValueError(
                "an openapi server's command must be the http(s):// URL of its OpenAPI "
                "document (or paste the document itself)"
            )
        return url, rest, ""
    if url:
        raise ValueError(
            "an openapi server takes its document's URL or the document itself, not both"
        )
    # Lazy: the bridge module patches FastMCP's OpenAPI tool on import, which only the
    # bridge serves; the control plane just borrows the parser.
    from app.bridge import openapi as bridge_openapi

    raw = document.encode()
    if len(raw) > bridge_openapi.MAX_DOCUMENT_BYTES:
        raise ValueError(
            f"OpenAPI document is larger than "
            f"{bridge_openapi.MAX_DOCUMENT_BYTES // (1024 * 1024)} MiB"
        )
    doc = bridge_openapi.parse_document(raw)  # DocumentError is a ValueError
    bridge_openapi.resolve_base_url(doc, "", rest[0] if rest else None)
    return "", rest, document


def normalize_graphql(
    command: str, args: Optional[list[str]], document: str = ""
) -> tuple[str, list[str], str]:
    """Validate + canonicalize a graphql server's (endpoint, [schema_url?], schema).

    ``command`` is always the API's ``http(s)://`` endpoint: every call goes there. The
    schema comes from one source: introspection of the endpoint (``args == []``, no stored
    schema), a schema file published at ``args[0]`` (SDL or introspection JSON, for an API
    with introspection turned off), or ``document`` (the schema itself, pasted or
    uploaded). A blank schema URL collapses to ``[]`` so the stored shape — and
    ``config_hash`` — is deterministic. A stored schema is parsed here with the bridge's
    own rules, so a bad one is a 400 rather than a failed start.
    """
    url = (command or "").strip()
    rest = [str(a).strip() for a in (args or []) if str(a).strip()]
    if not _is_http_url(url):
        raise ValueError(
            "a graphql server's command must be the http(s):// URL of its GraphQL endpoint"
        )
    if len(rest) > 1:
        raise ValueError("a graphql server takes at most one argument: a schema URL")
    if rest and not _is_http_url(rest[0]):
        raise ValueError("a graphql server's schema URL must be an http(s):// URL with a host")
    if not (document or "").strip():
        return url, rest, ""
    if rest:
        raise ValueError(
            "a graphql server takes its schema from a URL or from the schema itself, not both"
        )
    from app.bridge import graphql as bridge_graphql

    bridge_graphql.parse_schema(document)  # SchemaError is a ValueError
    return url, [], document


def normalize_oauth(
    runner: str,
    oauth: bool,
    scopes: Optional[str],
    client_id: Optional[str],
    client_secret: Optional[str],
) -> tuple[bool, str, Optional[str], Optional[str]]:
    """Canonicalize a server's upstream-OAuth config.

    OAuth only applies to the ``remote`` runner (there's no upstream URL to authenticate
    against otherwise), so it is forced off for every other runner and the fields are
    cleared — keeping ``config_hash`` stable and preventing a stray secret from riding
    along on a local server. Blank strings collapse to ``""`` / ``None`` so the stored
    shape is deterministic. A client secret without a client id is meaningless (there's
    no static client to authenticate) — reject it rather than silently drop it.
    """
    if runner != "remote" or not oauth:
        return False, "", None, None
    scopes = (scopes or "").strip()
    client_id = (client_id or "").strip() or None
    # A client secret is an OPAQUE credential — never .strip() it. A provider-issued
    # secret can legitimately begin or end with whitespace, and trimming would store a
    # different value, so the token exchange would authenticate with the wrong secret and
    # be rejected. Only an empty string counts as "absent".
    client_secret = client_secret or None
    if client_secret and not client_id:
        raise ValueError("an OAuth client secret requires a client id")
    return True, scopes, client_id, client_secret


_OAUTH_CLIENT_MODES = ("inherit", "auto", "cimd", "dcr")


def normalize_oauth_client_mode(runner: str, oauth: bool, mode: Optional[str]) -> str:
    """Canonicalize the per-server client-identity mode. Blank/None (including the ''
    an ADD COLUMN migration leaves on old rows) reads as 'inherit'; unknown values are
    rejected; a non-OAuth or non-remote server is forced back to 'inherit' so a
    converted row can't carry a stale pick."""
    mode = (mode or "inherit").strip() or "inherit"
    if mode not in _OAUTH_CLIENT_MODES:
        raise ValueError(f"invalid oauth_client_mode: {mode!r} (one of {_OAUTH_CLIENT_MODES})")
    if runner != "remote" or not oauth:
        return "inherit"
    return mode


# --- docker (OCI image) normalization ------------------------------------------
# The canonical stored shape for a docker server is minimal (SSOT): command = image
# reference, args = the CONTAINER's own arguments, env = the env map. A pasted
# mcpServers entry, though, gives a full `docker run …` invocation; normalize_docker is
# the single place that parses that into the canonical shape so the row (and its
# config_hash) is deterministic and the docker runner can synthesize its own hardened argv.
# Only real docker launchers: the docker runner always execs `docker` (DOCKER_BIN), so we
# must NOT silently reclassify a `podman …` config as this runner — it would run against a
# different daemon (or fail). A podman config instead falls through to the `command` runner,
# which launches it verbatim.
_DOCKER_LAUNCHERS = {"docker", "docker.exe"}

# Runners that execute ``command`` verbatim as a local process (passthrough, no hardening,
# full env). If any of these is pointed straight at the docker CLI it IS the docker runner and
# must be routed through it — otherwise it would launch containers ungated/unhardened with the
# control plane's full environment. (``remote`` is excluded: its command is a URL.)
LOCAL_EXEC_RUNNERS = {"npx", "uvx", "command"}


def _is_docker_launcher(command: str) -> bool:
    """True only when ``command`` invokes the docker CLI itself.

    A launcher is a bare ``docker``/``docker.exe`` or a filesystem path to it
    (``/usr/local/bin/docker``, ``./docker``, ``~/bin/docker``,
    ``C:\\Program Files\\Docker\\docker.exe``). An OCI image reference whose final path
    segment is literally ``docker`` (the official ``docker`` image, ``docker.io/library/docker``,
    ``ghcr.io/acme/docker``) ALSO has basename ``docker`` but is NOT a launcher — reclassifying it
    or parsing it as a full ``docker run`` invocation would drop the real image and misread the
    container's own args. A registry ref is distinguished from a path because it is neither
    absolute, relative, home-anchored, nor a Windows drive path."""
    c = command.strip()
    if _launcher_basename(c) not in _DOCKER_LAUNCHERS:
        return False
    norm = c.replace("\\", "/")
    if "/" not in norm:
        return True  # a bare launcher name (no path separator) is the CLI
    # A path to the CLI: absolute/relative/home-anchored (POSIX), or a Windows drive path.
    return norm[0] in "/.~" or (len(c) >= 2 and c[1] == ":")


def _is_docker_command(command: str) -> bool:
    """Like ``_is_docker_launcher`` but for a SHELL command-word position, where any path whose
    basename is ``docker`` is unambiguously an executable — including a bare relative path like
    ``bin/docker`` that the image-field check treats as an OCI reference."""
    if _is_docker_launcher(command):
        return True
    return "/" in command.strip().replace("\\", "/") and _launcher_basename(command) in _DOCKER_LAUNCHERS


# Thin wrappers that stand in FRONT of the real command without being the command themselves:
# they exec their remaining argv (``sudo docker …`` is a docker launch; ``python --backend docker``
# is not). Several also accept leading ``NAME=VALUE`` assignments. Peeling these keeps detection
# focused on the actual command word. ``eval`` is handled separately (its args ARE shell input).
_SHELL_CMD_PREFIXES = {"exec", "sudo", "doas", "env", "nohup", "setsid", "command", "builtin",
                       "nice", "ionice", "taskset", "chrt", "unshare", "nsenter", "prlimit",
                       "setpriv", "strace", "timeout", "xargs", "stdbuf", "flock", "chroot",
                       "runuser", "su", "watch", "systemd-run", "script"}


# Wrappers whose run form accepts leading ``NAME=VALUE`` assignments before the command.
_WRAPPERS_ACCEPTING_ASSIGNMENTS = {"env", "sudo", "doas"}

# Wrappers whose first bare operand is NOT the command but a positional value the wrapper consumes
# (``timeout DURATION COMMAND …`` / ``flock FILE COMMAND …`` / ``chroot NEWROOT COMMAND …``).
_WRAPPERS_WITH_LEADING_OPERAND = {"timeout", "flock", "chroot"}

# Generous bound on wrapper-nesting depth. Real configs nest a couple; hitting this many is
# pathological (an ``env env … env docker`` stack) and is resolved conservatively (see below).
_MAX_WRAPPER_PEELS = 64

# Shells whose ``-c STRING`` argument is itself a command line we must look inside. ``rbash`` is
# Bash in restricted mode and still honors ``-c``.
_SHELL_LAUNCHERS = {"sh", "bash", "rbash", "dash", "ash", "zsh", "ksh"}


# Shell reserved words / keywords that can PRECEDE the real command in a simple-command position
# (``if docker …``, ``! docker …``). Skipping them keeps the scan on the command the shell actually
# executes. ``time`` and ``coproc`` are handled explicitly (they take options / an optional name);
# ``for``/``select``/``case`` are in _SHELL_DECL_KEYWORDS (their next word is a name/subject).
_SHELL_RESERVED_WORDS = {
    "if", "then", "elif", "else", "fi", "while", "until", "do", "done", "for", "case", "esac",
    "select", "function", "!", "{", "}", "[[", "]]", "in",
}

# Keywords immediately followed by a NAME (loop variable) or SUBJECT (case value) — not a command.
_SHELL_DECL_KEYWORDS = {"for", "select", "case"}

# Per-wrapper VALUE-taking options, listed as long forms and as bare short letters (for clustered
# short options like ``-Eu``). Arity is wrapper-specific: ``nice -n 10`` / ``exec -a name`` take a
# value but ``sudo -n`` (``--non-interactive``) does NOT — a shared table would swallow the real
# ``docker`` after ``sudo -n``. env's ``-S``/``--split-string`` is value-bearing too but handled
# specially (its value is itself a command line), so it is NOT listed here.
_WRAPPER_VALUE_LONG = {
    "sudo": {"--user", "--group", "--prompt", "--close-from", "--host", "--role", "--type",
             "--other-user", "--chroot", "--command-timeout", "--chdir"},
    "doas": {"--user"},
    "env": {"--unset", "--chdir"},
    "nice": {"--adjustment"},
    "ionice": {"--class", "--classdata", "--pid"},
    "taskset": {"--cpu-list"},
    # unshare's namespace flags (``-m``/``-p``/…) take only an OPTIONAL ``=file`` arg (never a
    # space-separated one), so they don't swallow the command; only these take a required value.
    "unshare": {"--map-user", "--map-group", "--map-users", "--map-groups", "--setgroups",
                "--propagation", "--setuid", "--setgid", "--root", "--wd"},
    # nsenter's namespace flags take only an OPTIONAL ``=file`` arg; only these consume a value.
    "nsenter": {"--target", "--setuid", "--setgid"},
    "strace": {"--output", "--attach", "--trace", "--string-limit", "--user", "--env",
               "--seccomp-bpf", "--columns", "--summary-sort-by", "--interruptible"},
    # prlimit's ``--<resource>=<limit>`` options are inline ``=`` forms (no swallowed operand); only
    # ``--pid``/``--output`` take a separate value. ``--pid`` targets an existing process (no child).
    "prlimit": {"--pid", "--output"},
    "setpriv": {"--reuid", "--regid", "--groups", "--securebits", "--pdeathsig", "--selinux-label",
                "--apparmor-profile", "--ambient-caps", "--inh-caps", "--bounding-set",
                "--init-groups", "--landlock-access", "--landlock-rule"},
    "exec": set(),
    "timeout": {"--signal", "--kill-after"},
    "xargs": {"--replace", "--max-args", "--max-procs", "--max-chars", "--delimiter",
              "--arg-file", "--max-lines", "--eof", "--process-slot-var"},
    "stdbuf": {"--input", "--output", "--error"},
    "flock": {"--timeout", "--wait", "--conflict-exit-code"},
    "chroot": {"--userspec", "--groups"},
    "runuser": {"--user", "--group", "--supp-group", "--shell", "--session-command", "--login"},
    "su": {"--group", "--supp-group", "--shell", "--session-command"},
    "watch": {"--interval"},
    # ``systemd-run [OPTIONS] COMMAND`` runs COMMAND in a transient unit; boolean flags like
    # ``--scope``/``--pty`` are absent here so the command word is still reached, while these
    # separate-token value options are consumed so a property/env value isn't misread as the command.
    "systemd-run": {"--property", "--setenv", "--machine", "--host", "--unit", "--slice",
                    "--description", "--uid", "--gid", "--nice", "--working-directory",
                    "--service-type", "--on-active", "--on-boot", "--on-startup",
                    "--on-unit-active", "--on-unit-inactive", "--on-calendar", "--timer-property",
                    "--path-property", "--socket-property"},
}
_WRAPPER_VALUE_SHORT = {
    "sudo": set("ugpChrtURTD"),
    "doas": set("uC"),
    "env": set("uC"),
    "nice": set("n"),
    "ionice": set("cnp"),  # -c class, -n classdata, -p pid
    "taskset": set("cp"),  # -c cpu-list, -p pid
    "unshare": set("SGRw"),  # -S setuid, -G setgid, -R root, -w wd (namespace flags are boolean)
    "nsenter": set("tSG"),   # -t target, -S setuid, -G setgid (namespace flags are boolean)
    # strace value options: -o out, -p pid, -e expr, -s strlen, -u user, -E env, -a col, -O ovh,
    # -S sortby, -b syscall, -I interruptible, -P path.
    "strace": set("opesuEaOSbIP"),
    "prlimit": set("po"),    # -p pid, -o output
    "exec": set("a"),
    "timeout": set("sk"),
    # -I replstr, -n num, -P procs, -s size, -d delim, -a file, -E eof, -L/-l num
    "xargs": set("InPsdaELl"),
    "stdbuf": set("ioe"),  # -i/-o/-e BUFMODE
    "flock": set("wE"),    # -w timeout, -E exit-code
    "runuser": set("ugGs"),  # -u user, -g group, -G supp-group, -s shell (-c handled specially)
    "su": set("gGs"),        # su takes the user as a positional, not -u
    "watch": set("n"),       # -n interval
    "systemd-run": set("pEMH"),  # -p property, -E setenv, -M machine, -H host (others are boolean)
}

# Wrappers whose ``-c``/``--command`` option runs its value through a shell (inspect it as script).
# util-linux ``script -c COMMAND typescript`` runs COMMAND via ``sh -c`` (its other operand is the
# output file, consumed like the su/runuser user positional).
_WRAPPERS_WITH_SHELL_C = {"runuser", "su", "script"}

# Characters that end a simple command and (re)open a command position when UNQUOTED: control
# operators (``;`` ``&`` ``|`` newline) and subshell parens. Command substitution (``$(…)`` and
# backticks) is extracted separately so it is caught even inside double quotes.
_SHELL_OPERATOR_CHARS = ";&|\n()"


def _looks_like_assignment(word: str) -> bool:
    """True when ``word`` is a shell ``NAME=VALUE`` assignment (a valid identifier before ``=``).

    Distinguishes ``FOO=bar`` (a leading assignment the shell applies, then runs the next word)
    from an option like ``--backend=docker`` (not an assignment — the command is elsewhere)."""
    eq = word.find("=")
    if eq <= 0:
        return False
    name = word[:eq]
    return (name[0].isalpha() or name[0] == "_") and all(c.isalnum() or c == "_" for c in name)


def _is_shell_name(word: str) -> bool:
    """True when ``word`` is a valid POSIX identifier (a shell function/variable name)."""
    return bool(word) and (word[0].isalpha() or word[0] == "_") and all(
        c.isalnum() or c == "_" for c in word)


# GNU ``env -S`` escape sequences that differ from ordinary shell/``shlex`` handling: ``\_`` is a
# SEPARATOR (a space that env splits on), the whitespace escapes act as separators too, and ``\c``
# ends processing. Normalizing them before splitting means ``env -S 'docker\_run'`` is seen as the
# two words env would exec, not the single token ``docker_run``.
_ENV_S_ESCAPES = {"_": " ", "t": " ", "n": " ", "r": " ", "f": " ", "v": " ",
                  "\\": "\\", "#": "#", "$": "$"}


def _normalize_env_split(value: str) -> str:
    """Apply GNU ``env -S`` escape handling (``\\_`` → separator, ``\\c`` → stop, …) so the value can
    be tokenized the way env itself would split it."""
    out: list[str] = []
    i, n = 0, len(value)
    while i < n:
        ch = value[i]
        if ch == "\\" and i + 1 < n:
            nxt = value[i + 1]
            if nxt == "c":  # \c ends processing — drop the rest
                break
            out.append(_ENV_S_ESCAPES.get(nxt, nxt))
            i += 2
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _split_string_command(value: str, rest: list[str]) -> tuple[str, list[str]]:
    """Parse env ``-S``'s split-string value (a whole command line env splits and execs) into
    (command, args), appending any tokens that followed the ``-S`` option.

    The split words are env's OWN remaining argv, so they re-enter env's grammar: a leading ``--``
    or ``NAME=VALUE`` assignment must be honored (``env -S '-- docker …'`` /
    ``env -S 'FOO=bar docker …'`` both exec docker). Returning ``("env", words)`` lets the wrapper
    peel loop reprocess them rather than taking ``words[0]`` as the command verbatim."""
    normalized = _normalize_env_split(value)
    try:
        words = shlex.split(normalized)
    except ValueError:
        words = normalized.split()
    return "env", list(words) + list(rest)


def _read_delimited(command_string: str, start: int, closer: str) -> tuple[str, int]:
    """Read a substitution body from ``start`` until the matching UNQUOTED ``closer`` (``)`` for
    ``$(…)`` — balancing nested parens — or the next backtick), honoring single/double quotes so a
    quoted delimiter inside the body (``$(printf ')' ; docker …)``) does not end it early. Returns
    (inner_text, index_past_closer)."""
    depth = 1
    j, n = start, len(command_string)
    quote: Optional[str] = None
    while j < n:
        ch = command_string[j]
        if quote is not None:
            if ch == "\\" and quote == '"' and j + 1 < n:
                j += 2
                continue
            if ch == quote:
                quote = None
            j += 1
            continue
        if ch == "\\" and j + 1 < n:
            j += 2
            continue
        if ch in ("'", '"'):
            quote = ch
            j += 1
            continue
        if closer == ")":
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    return command_string[start:j], j + 1
        elif ch == closer:  # backtick
            return command_string[start:j], j + 1
        j += 1
    return command_string[start:j], j


def _command_substitutions(command_string: str) -> list[str]:
    """Return the inner text of every ``$(…)`` and backtick command substitution the shell would
    execute — i.e. NOT inside single quotes (double quotes still run substitutions). Quotes inside a
    substitution body are honored while balancing. Lets the guard see ``echo "$(docker run …)"``
    where the substitution runs docker before the visible command does."""
    subs: list[str] = []
    i, n = 0, len(command_string)
    quote: Optional[str] = None
    while i < n:
        ch = command_string[i]
        if quote == "'":  # single quotes suppress substitution entirely
            if ch == "'":
                quote = None
            i += 1
            continue
        if quote == '"':
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == '"':
                quote = None
                i += 1
                continue
            # inside double quotes: fall through — $(…)/backticks still execute
        else:
            if ch == "\\" and i + 1 < n:  # escaped: never opens a substitution
                i += 2
                continue
            if ch == "'":
                quote = "'"
                i += 1
                continue
            if ch == '"':
                quote = '"'
                i += 1
                continue
        if ch == "$" and i + 1 < n and command_string[i + 1] == "(":
            body, i = _read_delimited(command_string, i + 2, ")")
            subs.append(body)
            continue
        if ch == "`":
            body, i = _read_delimited(command_string, i + 1, "`")
            subs.append(body)
            continue
        i += 1
    return subs


def _split_shell_commands(command_string: str) -> list[str]:
    """Split a shell command line into simple-command segments at unquoted operators.

    A hand-rolled scan (not ``shlex``) so glued operators split correctly: ``true&&docker`` and
    ``x;docker`` must yield a ``docker`` segment, where ``shlex.split`` alone leaves them as one
    word. Single/double quotes and backslash escapes are honored so an operator inside a quoted
    argument is NOT a boundary. Empty segments are harmless (they resolve to no command)."""
    segments: list[str] = []
    buf: list[str] = []
    quote: Optional[str] = None
    i, n = 0, len(command_string)
    while i < n:
        ch = command_string[i]
        if quote is not None:
            # Inside double quotes a backslash escapes the next char (so an escaped " doesn't close
            # the quote); single quotes are fully literal.
            if ch == "\\" and quote == '"' and i + 1 < n:
                buf.append(ch)
                buf.append(command_string[i + 1])
                i += 2
                continue
            buf.append(ch)
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
            buf.append(ch)
            i += 1
            continue
        if ch == "\\" and i + 1 < n:  # an escaped char is literal, never an operator
            buf.append(ch)
            buf.append(command_string[i + 1])
            i += 2
            continue
        if ch == "(" and _is_shell_name("".join(buf).strip()):
            # POSIX function definition ``NAME ()`` — keep the ``()`` attached to the name so the
            # segment stays a recognizable declaration instead of splitting into a bare ``NAME``
            # command at the paren (which would misread ``docker() { … }`` as a docker launch).
            j = i + 1
            while j < n and command_string[j] == " ":
                j += 1
            if j < n and command_string[j] == ")":
                buf.append("()")
                i = j + 1
                continue
        if ch in _SHELL_OPERATOR_CHARS:
            segments.append("".join(buf))
            buf = []
            i += 1
            continue
        buf.append(ch)
        i += 1
    segments.append("".join(buf))
    return segments


def _strip_wrappers(command: str, args: Optional[list[str]],
                    collected_assignments: Optional[dict[str, str]] = None
                    ) -> tuple[str, Optional[list[str]]]:
    """Peel thin wrappers (``env``/``sudo``/``doas``/``nice``/``exec``/…) off the front so the real
    command underneath is what gets inspected. Honors leading ``NAME=VALUE`` assignments (env/sudo/
    doas), per-wrapper value options — including clustered short options (``sudo -Eu root``) and env
    ``-S``/``-vS`` split strings — and ``--`` end-of-options, so ``sudo -u root docker`` /
    ``nice -n 10 docker`` / ``exec -a x docker`` aren't misread. Loops so nested wrappers
    (``sudo env docker``) fully peel; if the (generous) nesting bound is hit while still on a
    wrapper — pathological ``env env … env docker`` stacking — it resolves conservatively to a
    docker launcher rather than giving up and reporting the outer wrapper as safe.

    When ``collected_assignments`` is supplied, ``NAME=VALUE`` prefixes the wrapper applies to the
    child (``env D=docker sh -c '"$D" …'``) are recorded into it, so the child shell's expansion of
    ``$D`` can be resolved by the caller."""
    for _ in range(_MAX_WRAPPER_PEELS):
        base = _launcher_basename(command)
        if base not in _SHELL_CMD_PREFIXES:
            return command, args
        tokens = list(args or [])
        peeled: Optional[tuple[str, Optional[list[str]]]] = None
        # ``watch`` runs its operand string through ``sh -c`` by default, but ``-x``/``--exec``
        # passes the argv straight to ``exec`` instead. Track which form applies to this wrapper.
        watch_exec = False
        # ``sudo -s``/``-i`` (``--shell``/``--login``) pass any trailing command to the target
        # user's shell via ``-c`` (joining the operands), so it is a shell command line, not argv.
        sudo_shell = False
        # ``taskset`` runs ``taskset MASK COMMAND`` (a leading affinity-mask operand) unless
        # ``-c``/``--cpu-list`` supplies the affinity instead (then the first operand IS the
        # command); ``-p``/``--pid`` operates on an existing process and launches nothing.
        taskset_cpulist = False
        taskset_pid = False
        # ``chrt [policy flags] PRIORITY COMMAND`` runs a command after its scheduling priority
        # operand, unless ``-p``/``--pid`` targets an existing process (then nothing is launched).
        chrt_pid = False
        # ``su``/``runuser`` take a USER positional before their ``-c COMMAND`` (``su root -c …``);
        # skip it (and a leading login ``-``) so the ``-c`` shell command is still reached.
        shell_c_user_seen = False
        # ``runuser -u USER [--] COMMAND`` gives the user via ``-u``/``--user`` instead of a
        # positional, so in that mode the first bare operand is the COMMAND, not the user.
        runuser_user_opt_seen = False
        i = 0
        while i < len(tokens):
            tok = tokens[i]
            if not isinstance(tok, str):
                return command, args
            if base in _WRAPPERS_WITH_SHELL_C and (
                    tok in ("-c", "--command", "--session-command")
                    or tok.startswith(("--command=", "--session-command="))
                    # a clustered short option that includes ``c`` (``su -lc COMMAND``): its value is
                    # the next token, exactly like a bare ``-c``.
                    or (tok.startswith("-") and not tok.startswith("--") and tok.endswith("c"))):
                # ``runuser/su -c COMMAND`` (also ``--session-command``) runs COMMAND via the shell.
                value = tok.split("=", 1)[1] if "=" in tok else (
                    tokens[i + 1] if i + 1 < len(tokens) else "")
                peeled = ("sh", ["-c", value])
                break
            if tok == "--":  # end of the wrapper's options — the next token is the command
                rest = tokens[i + 1:]
                if base == "taskset":  # ``taskset -- MASK COMMAND`` — the mask still precedes it
                    if not taskset_pid:
                        start = 0 if taskset_cpulist else 1
                        peeled = (rest[start], list(rest[start + 1:])) if len(
                            rest) > start else None
                elif base == "chrt":  # ``chrt -- PRIORITY COMMAND``
                    if not chrt_pid:
                        peeled = (rest[1], list(rest[2:])) if len(rest) > 1 else None
                elif base in _WRAPPERS_WITH_LEADING_OPERAND:
                    # ``timeout -- DURATION COMMAND``: -- ends options, but the required positional
                    # (duration) still precedes the command.
                    peeled = (rest[1], list(rest[2:])) if len(rest) > 1 else None
                elif rest:
                    peeled = (rest[0], list(rest[1:]))
                break
            if tok.startswith("--"):  # long option
                name = tok.split("=", 1)[0]
                if base == "env" and name == "--split-string":
                    if "=" in tok:
                        peeled = _split_string_command(tok.split("=", 1)[1], tokens[i + 1:])
                    else:
                        value = tokens[i + 1] if i + 1 < len(tokens) else ""
                        peeled = _split_string_command(value, tokens[i + 2:])
                    break
                if base == "watch" and name == "--exec":
                    watch_exec = True
                if base == "sudo" and name in ("--shell", "--login"):
                    sudo_shell = True
                if base == "taskset" and name == "--cpu-list":
                    taskset_cpulist = True
                if base == "taskset" and name == "--pid":
                    taskset_pid = True
                if base == "chrt" and name == "--pid":
                    chrt_pid = True
                if base == "runuser" and name == "--user":
                    runuser_user_opt_seen = True
                if "=" not in tok and name in _WRAPPER_VALUE_LONG.get(base, frozenset()):
                    i += 2  # separate value
                else:
                    i += 1  # boolean, or inline --opt=value
                continue
            if tok.startswith("-") and tok != "-":  # short-option cluster, e.g. -Eu / -vS
                letters = tok[1:]
                # ``command -v``/``-V`` only PRINT information about a name — they do not execute it,
                # so ``command -v docker`` is a lookup, not a launch. Resolve to a non-launcher.
                if base == "command" and ("v" in letters or "V" in letters):
                    return "", None
                if base == "watch" and "x" in letters:
                    watch_exec = True
                if base == "sudo" and ("s" in letters or "i" in letters):
                    sudo_shell = True
                if base == "taskset" and "c" in letters:
                    taskset_cpulist = True
                if base == "taskset" and "p" in letters:
                    taskset_pid = True
                if base == "chrt" and "p" in letters:
                    chrt_pid = True
                if base == "runuser" and "u" in letters:
                    runuser_user_opt_seen = True
                short_vals = _WRAPPER_VALUE_SHORT.get(base, frozenset())
                handled = False
                for k, c in enumerate(letters):
                    if base == "env" and c == "S":  # split-string: value is rest-of-cluster or next
                        inline = letters[k + 1:]
                        if inline:
                            peeled = _split_string_command(inline, tokens[i + 1:])
                        else:
                            value = tokens[i + 1] if i + 1 < len(tokens) else ""
                            peeled = _split_string_command(value, tokens[i + 2:])
                        handled = True
                        break
                    if c in short_vals:
                        i += 1 if letters[k + 1:] else 2  # value inline in cluster, else next token
                        handled = True
                        break
                if peeled is not None:
                    break
                if not handled:
                    i += 1  # boolean-only cluster
                continue
            if base in _WRAPPERS_ACCEPTING_ASSIGNMENTS and _looks_like_assignment(tok):
                if collected_assignments is not None:  # env/sudo apply this to the child's env
                    name, value = tok.split("=", 1)
                    collected_assignments[name] = value
                i += 1
                continue
            if sudo_shell:  # ``sudo -s COMMAND …`` — the operands are a shell command line
                operands = tokens[i:]
                peeled = ("sh", ["-c", " ".join(str(t) for t in operands)])
                break
            if base == "taskset":
                if taskset_pid:  # ``taskset -p … PID`` — no command is launched
                    break  # peeled stays None → resolve to the (non-launcher) taskset itself
                operands = tokens[i:]
                # Without ``-c``/``--cpu-list`` the first operand is the affinity MASK and the
                # command follows it; with it, the first operand IS the command.
                start = 0 if taskset_cpulist else 1
                peeled = (operands[start], list(operands[start + 1:])) if len(
                    operands) > start else None
                break
            if base == "chrt":
                if chrt_pid:  # ``chrt -p … PID`` — operates on a process, launches nothing
                    break
                operands = tokens[i:]  # first operand is the PRIORITY; the command follows it
                peeled = (operands[1], list(operands[2:])) if len(operands) > 1 else None
                break
            if base in _WRAPPERS_WITH_LEADING_OPERAND:
                # ``timeout DURATION COMMAND …`` / ``flock FILE COMMAND …``: this bare token is the
                # positional the wrapper consumes, so the command is the NEXT token.
                rest = tokens[i + 1:]
                if base == "flock" and rest and rest[0] in ("-c", "--command"):
                    # ``flock FILE -c COMMAND`` runs COMMAND through the shell — inspect it as such.
                    peeled = ("sh", ["-c"] + list(rest[1:2]))
                else:
                    peeled = (rest[0], list(rest[1:])) if rest else None
                break
            if base == "watch":
                # ``watch COMMAND …`` joins its operands and runs them through ``sh -c`` — so the
                # single-string form ``watch 'docker run …'`` still reaches the CLI. With
                # ``-x``/``--exec`` watch execs the argv directly, so the first operand is the command.
                operands = tokens[i:]
                if watch_exec:
                    peeled = (operands[0], list(operands[1:])) if operands else None
                else:
                    peeled = ("sh", ["-c", " ".join(str(t) for t in operands)])
                break
            if base in _WRAPPERS_WITH_SHELL_C and (
                    tok == "-" or (not shell_c_user_seen and not runuser_user_opt_seen)):
                # ``su [-] USER -c COMMAND`` / ``runuser -l USER -c COMMAND`` — the login dash and the
                # USER positional precede the ``-c`` shell command, so skip them to reach it. But when
                # ``runuser -u USER`` already supplied the user, no positional user precedes the
                # command, so this bare token IS the command (fall through below).
                if tok != "-":
                    shell_c_user_seen = True
                i += 1
                continue
            peeled = (tok, list(tokens[i + 1:]))  # first bare token is the wrapped command
            break
        if peeled is None:
            return command, args
        command, args = peeled
    # Bound exhausted while still peeling wrappers — treat the chain as reaching docker.
    return "docker", list(args or [])


def _redirection_span(word: str) -> Optional[str]:
    """Classify ``word`` as a shell redirection: ``"attached"`` (target glued, e.g. ``>/dev/null``,
    ``2>err``), ``"bare"`` (operator only, target is the NEXT token, e.g. ``>``, ``2>``, ``>&``), or
    ``None`` (not a redirection). Lets ``>/dev/null docker run`` reach ``docker``."""
    k = 0
    while k < len(word) and word[k].isdigit():
        k += 1
    if k < len(word) and word[k] == "&" and k + 1 < len(word) and word[k + 1] in "<>":
        k += 1  # &> / &>> form
    if k >= len(word) or word[k] not in "<>":
        return None
    while k < len(word) and word[k] in "<>&":
        k += 1
    return "attached" if k < len(word) else "bare"


def _declared_function_name(words: list[str], idx: int) -> Optional[str]:
    """The shell function NAME a declaration at command position ``idx`` defines, else ``None``.

    Covers bash's ``function NAME`` keyword form and the POSIX ``NAME () { … }`` form — whose ``()``
    may be a token glued to the name (``docker()``), split off (``docker`` ``()``), or half-glued
    (``docker(``) under ``shlex``. A declaration is not a launch, and the NAME then shadows the CLI
    for later commands."""
    if idx >= len(words):
        return None
    w = words[idx]
    if w == "function":
        if idx + 1 < len(words):
            name = words[idx + 1].rstrip("(){}")
            return name if _is_shell_name(name) else None
        return None
    if "(" in w:  # ``NAME()`` / ``NAME(`` glued to the name
        name = w[: w.index("(")]
        return name if _is_shell_name(name) else None
    if _is_shell_name(w) and idx + 1 < len(words) and words[idx + 1].startswith("("):
        return w  # ``NAME ()`` — the ``()`` is a separate token
    return None


def _segment_invokes_docker(segment: str) -> bool:
    """True when a simple-command segment's command word is (literally) the docker CLI.

    Leading redirections, ``NAME=VALUE`` assignments, shell reserved words, and ``for``/``case``
    subjects are skipped to reach the command word; a ``function NAME`` / ``NAME () { … }`` in command
    position is a declaration, not a launch. DELIBERATELY LITERAL — no variable/alias/function-body
    resolution (see ``_shell_invokes_docker``)."""
    try:
        words = shlex.split(segment)
    except ValueError:
        words = segment.split()
    idx = 0
    while idx < len(words):
        w = words[idx]
        span = _redirection_span(w)
        if span == "attached":  # e.g. >/dev/null (target glued) — skip the redirection
            idx += 1
            continue
        if span == "bare":  # e.g. > /dev/null (operator, target is the next token) — skip both
            idx += 2
            continue
        if w == "in":
            # after ``in`` (of ``for``/``case``) the rest of this segment is a word-list / case
            # pattern, not a command — ``case docker in docker) …`` / ``for x in docker …``.
            return False
        if w == "function":  # `function NAME [()] { … }` — NAME is a declaration, not a command
            idx += 2
            continue
        if w in _SHELL_DECL_KEYWORDS:  # for/select/case: the NEXT word is a var/subject, not a cmd
            idx += 2
            continue
        if w == "time":  # `time [-p] pipeline` — skip the keyword and its options
            idx += 1
            while idx < len(words) and words[idx] in ("-p", "--portability", "--"):
                idx += 1
            break
        if w in _SHELL_RESERVED_WORDS or _looks_like_assignment(w):
            idx += 1
            continue
        break
    if idx >= len(words):
        return False
    if _declared_function_name(words, idx) is not None:
        return False  # a ``function NAME`` / ``NAME () { … }`` declaration — not a launch
    if words[idx] == "eval":
        # ``eval`` re-parses its (space-joined) operands as a fresh shell command line, so the
        # literal ``eval "docker run …"`` launches docker without ever peeling a wrapper or shell.
        return _shell_command_invokes_docker(" ".join(words[idx + 1:]))
    if words[idx] == "trap":
        # ``trap ACTION [signal…]`` runs ACTION as a shell command line when the trap fires, so the
        # literal ``trap 'docker run alpine' EXIT`` (or POSIX ``… 0``) launches docker. ACTION is the
        # first operand; the reset form (``trap - EXIT``) and options (``trap -p``/``-l``) start with
        # ``-`` and carry no runnable command.
        action = next((w for w in words[idx + 1:] if not w.startswith("-")), None)
        return _shell_command_invokes_docker(action) if action is not None else False
    return _shell_invokes_docker(words[idx], words[idx + 1:])


def _shell_command_invokes_docker(command_string: str) -> bool:
    """True when any simple command in a shell ``-c`` string is (literally) a docker launch — a
    command substitution running docker (``echo "$(docker run)"``), or a segment whose command word
    is the docker CLI (``foo && docker run``). Literal only; no variable/alias/function resolution."""
    # POSIX shells delete an unquoted backslash-newline (line continuation) before tokenizing, so
    # ``doc\<newline>ker run`` executes ``docker run``. Fold these out first so a continuation can't
    # split the docker command word across the boundary. Backslash-newline inside single quotes is
    # literal, not a continuation, but folding it there only ever alters quoted argument text (never a
    # command word), so it cannot manufacture a false docker launch.
    command_string = command_string.replace("\\\n", "")
    if any(_shell_command_invokes_docker(sub) for sub in _command_substitutions(command_string)):
        return True
    return any(_segment_invokes_docker(seg) for seg in _split_shell_commands(command_string))


def _shell_invokes_docker(command: str, args: Optional[list[str]]) -> bool:
    """Best-effort guard for shell-wrapped docker CLI launches.

    Peels thin wrappers (``sudo``/``env``/``nice``/``timeout``/``su -c``/…) to the real command; if
    that is the docker CLI, or a shell whose ``-c`` string contains a literal docker command, it is a
    launch. DELIBERATELY LITERAL: recognizes the docker command word behind wrappers, operators, and
    ``-c`` strings — the shapes a real config uses — NOT obfuscation via variables, aliases,
    functions, or computed output. Deciding the latter is undecidable, and the actual containment is
    the environment scrub (the bridge starts local-exec children without the elevator's secrets — see
    ``bridge.host._child_env`` and docs/security.md); this is cheap defense-in-depth. Mutually
    recursive with the ``-c`` inspector; recursion shrinks the input, so it terminates."""
    command, args = _strip_wrappers(command, args)
    if _is_docker_command(command):
        return True
    if _launcher_basename(command) not in _SHELL_LAUNCHERS:
        return False
    tokens = list(args or [])
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if not isinstance(tok, str):
            return False
        # POSIX shells take the command string after -c (options may cluster, e.g. -lc; a long option
        # merely containing 'c' like --norc is not -c). The first -c wins.
        if tok == "-c" or (tok.startswith("-") and not tok.startswith("--") and "c" in tok[1:]):
            return i + 1 < len(tokens) and _shell_command_invokes_docker(str(tokens[i + 1]))
        # ``-o option`` / ``-O shopt`` (and long forms) consume the next token — skip both.
        if tok in ("-o", "+o", "-O", "+O", "--rcfile", "--init-file"):
            i += 2
            continue
        # The first non-option operand is the SCRIPT FILE (its argv follows) — not a -c string. Its
        # contents (and the ``$0``/``$1``/``$@`` positional params passed as later argv) are external,
        # mutable input we deliberately do NOT read: this is a literal-syntax guard, and the env scrub
        # is what actually contains a script that reaches docker. See ``local_exec_invokes_docker``.
        if tok == "--" or not tok.startswith("-"):
            return False
        i += 1
    return False


def local_exec_invokes_docker(runner: str, command: str, args: Optional[list[str]]) -> bool:
    """True when a local-exec server would invoke the docker CLI outside the docker runner (a
    best-effort literal check — the env scrub is the real containment; see ``_shell_invokes_docker``).

    ACCEPTED LIMITATIONS (deliberately NOT chased — deciding them is undecidable and the env scrub,
    not this check, is what contains a docker launch): the contents of an external script file
    (``sh start.sh``); ``$0``/``$1``/``$@`` positional parameters or any variable/nameref expansion
    (``sh -c '"$0" run' docker``); Bash brace/ANSI-C expansions that compute a command word
    (``{docker,run}`` / ``$'docker'``); and cross-segment function/alias shadowing. These are
    obfuscation vectors, not the shapes a real config uses; the environment the child inherits carries
    none of the elevator's secrets regardless (see ``bridge.host._child_env`` and docs/security.md)."""
    if runner not in LOCAL_EXEC_RUNNERS:
        return False
    try:
        return _shell_invokes_docker(command, args)
    except RecursionError:
        # Pathologically nested ``$(…)``/``sh -c`` could exhaust the recursion limit — fail closed.
        return True


def setup_script_invokes_docker(runner: str, setup_script: Optional[str]) -> bool:
    """True when a local-exec server's setup script (run as ``/bin/sh -e -c``) would invoke the docker
    CLI. Best-effort literal check; the env scrub is the real containment."""
    if runner not in LOCAL_EXEC_RUNNERS or not setup_script:
        return False
    try:
        return _shell_command_invokes_docker(setup_script)
    except RecursionError:
        return True


# `docker run` flags that CONSUME the next token as their value (so we skip both). The
# table itself lives with the docker runner (SSOT, shared with the run_args option-arity
# walkers); an unknown value-taking flag is the accepted edge (it'd be read as a boolean
# and its value mistaken for the image — rare in practice).
_DOCKER_VALUE_FLAGS = DOCKER_RUN_VALUE_FLAGS


_ENV_FILE_WARNING = (
    "--env-file is not read — add its variables under Environment so they reach the container."
)

# Mount-family flags: dropped by the hardened runner (it doesn't bind host paths). Warn so a
# config that depended on a mount isn't silently imported as a broken server.
_DOCKER_MOUNT_FLAGS = frozenset({"-v", "--volume", "--mount", "--tmpfs"})

# --entrypoint is dropped too (the runner owns the invocation and can't override ENTRYPOINT),
# so a config relying on a custom entrypoint would silently start the image's default process.
_ENTRYPOINT_WARNING = (
    "--entrypoint is dropped — the docker runner uses the image's default entrypoint, so the "
    "server may start the wrong process."
)


def _mount_warning(flag: str) -> str:
    return (
        f"{flag} (a host mount) is dropped — the docker runner doesn't bind host paths; the "
        f"server may miss files/data it expected."
    )


# More host-side `docker run` flags the hardened runner owns (and therefore drops on import).
# Each silently changes behavior the operator likely intended, so surface a review warning
# rather than importing a quietly-wrong server.
_WORKDIR_FLAGS = frozenset({"-w", "--workdir"})
_NETWORK_FLAGS = frozenset({"--network", "--net"})
_USER_FLAGS = frozenset({"-u", "--user"})
_WORKDIR_WARNING = (
    "-w/--workdir is dropped — the docker runner uses the image's own WORKDIR, so a relative "
    "command/entrypoint may run from the wrong directory."
)
_NETWORK_WARNING = (
    "--network is dropped — the docker runner uses Docker's default bridge (egress ON), so a "
    "config that set --network none (isolation) or a custom/attached network no longer has it."
)
_PLATFORM_WARNING = (
    "--platform is dropped — the docker runner uses the host architecture, so a config pinning a "
    "platform (e.g. linux/amd64 on arm64) may pull the wrong image or fail with exec-format."
)
_PULL_WARNING = (
    "--pull is dropped — the docker runner uses Docker's default pull policy, so a config that set "
    "--pull always (refreshed tag) or --pull never (offline/reproducible) no longer applies."
)
_USER_WARNING = (
    "-u/--user is dropped — the docker runner runs as the image's default user, so a config that "
    "pinned a UID/GID (least-privilege or file permissions) no longer applies."
)
# --read-only is a BOOLEAN flag (no value), so it's caught in the boolean-skip path, not the
# value-flag branch — but dropping it silently weakens a config that hardened the rootfs.
_READ_ONLY_WARNING = (
    "--read-only is dropped — the hardened runner leaves the container root filesystem writable "
    "(Docker's default), so a config that made it read-only no longer does."
)


def _dropped_flag_warning(flag: str) -> Optional[str]:
    """Review warning for a ``docker run`` flag the hardened runner drops on import, or ``None``.

    The runner owns the whole invocation (it stores only image + container args), so every
    host-side run flag in a pasted config is dropped. Most are benign — they duplicate a
    hardening default or are meaningless under stdio — but a handful silently change intended
    behavior (a host mount, a custom entrypoint, an env-file, a workdir, network isolation, a
    pinned platform, a pull policy, a pinned user, a read-only rootfs); surface those so the
    imported server isn't quietly broken or silently weakened."""
    if flag in _DOCKER_MOUNT_FLAGS:
        return _mount_warning(flag)
    if flag == "--entrypoint":
        return _ENTRYPOINT_WARNING
    if flag == "--env-file":
        return _ENV_FILE_WARNING
    if flag in _WORKDIR_FLAGS:
        return _WORKDIR_WARNING
    if flag in _NETWORK_FLAGS:
        return _NETWORK_WARNING
    if flag == "--platform":
        return _PLATFORM_WARNING
    if flag == "--pull":
        return _PULL_WARNING
    if flag in _USER_FLAGS:
        return _USER_WARNING
    if flag == "--read-only":
        return _READ_ONLY_WARNING
    return None


# Global docker flags (BEFORE the subcommand) that consume the NEXT token as their value. Walking
# these by arity is what lets us find the real `run` subcommand even when a flag's value is itself
# the word "run" (e.g. a one-off context named "run": `docker --context run run img`).
_DOCKER_GLOBAL_VALUE_FLAGS = frozenset({
    "-H", "--host", "-l", "--log-level", "-c", "--context", "--config",
    "--tlscacert", "--tlscert", "--tlskey",
})


def _docker_run_index(tokens: list[str]) -> Optional[int]:
    """Index just AFTER the ``run`` subcommand in a docker arg list, or ``None`` if this isn't
    a ``docker run`` invocation.

    Recognizes ``docker run …``, the ``docker container run …`` long form, and leading global
    flags (``docker --context X run …``) — everything before ``run`` configures the CLI/daemon,
    not the container, so it's dropped. The pre-subcommand global flags are walked by VALUE ARITY
    (not a naive ``tokens.index("run")``) so a flag whose value is literally ``run`` — e.g. a
    context named ``run`` — isn't mistaken for the subcommand. Returns ``None`` (→ treat the
    command as a bare image ref) when the first non-flag token isn't ``run``/``container``, so an
    image whose basename is "docker" with container args isn't misparsed as a launcher."""
    i, n = 0, len(tokens)
    while i < n:
        tok = tokens[i]
        if not isinstance(tok, str):
            return None  # malformed token — caller treats command as a bare image ref
        if tok.startswith("-"):
            # A leading GLOBAL flag: skip it, plus its value when it takes one in the separated
            # form (inline ``--flag=value`` carries its own value, so it never eats the next token).
            if "=" not in tok and tok in _DOCKER_GLOBAL_VALUE_FLAGS:
                i += 2
            else:
                i += 1
            continue
        # First non-flag token is the subcommand.
        if tok == "container" and i + 1 < n and tokens[i + 1] == "run":
            return i + 2
        if tok == "run":
            return i + 1
        return None  # a plain word that isn't run/container — not a `docker run` (bare image ref)
    return None


# Global CLI flags (before `run`) that RETARGET which Docker daemon the command talks to. The
# runner always uses mcpelevator's own configured daemon (DOCKER_HOST), so these are dropped —
# but silently switching daemons is exactly the kind of change to surface for review.
_DAEMON_SELECT_FLAGS = frozenset({"-H", "--host", "-c", "--context"})
_DAEMON_WARNING = (
    "a daemon-selection flag (--context/-c/-H/--host) before `run` is dropped — the docker runner "
    "always targets mcpelevator's own configured Docker daemon (DOCKER_HOST), so the server may "
    "run on a different daemon than the pasted config selected."
)
# --config selects the CLI config DIRECTORY (which can hold registry credentials); dropping it
# means a private-image pull falls back to mcpelevator's own docker config and may fail.
_CONFIG_SELECT_FLAGS = frozenset({"--config"})
_CONFIG_WARNING = (
    "--config (a docker CLI config dir) before `run` is dropped — the docker runner uses "
    "mcpelevator's own docker config, so registry credentials in that config aren't used and a "
    "private-image pull may fail."
)


def _pre_run_flag_present(pre_run_tokens: list[str], flags: frozenset[str]) -> bool:
    """True if the tokens before ``run`` include any of ``flags`` (exact ``--context prod`` /
    ``-H tcp://…`` or inline ``--context=prod`` / ``--config=…``)."""
    return any(tok.split("=", 1)[0] in flags for tok in pre_run_tokens)


def _capture_env(token: str, env: dict[str, str], warnings: list[str]) -> None:
    """Fold a ``-e`` argument into the env map.

    ``VAR=value`` provides a value (the explicit env map still wins, via setdefault).
    A bare ``VAR`` (name-only passthrough) relied on a host env var in the original config;
    we can't read that, so we **scaffold** it as ``VAR=""`` and warn — this keeps the key
    present (the builder emits ``-e VAR`` and it shows up in the review form to fill in),
    rather than silently dropping a required secret so the server starts without it."""
    name, sep, val = token.partition("=")
    if not name:
        return
    if sep:
        env.setdefault(name, val)
    elif name not in env:
        env[name] = ""  # scaffold for review; the operator fills the value before enabling
        warnings.append(
            f"-e {name} relied on a host environment variable — set {name}'s value under "
            f"Environment before starting."
        )


def normalize_docker(
    command: str, args: Optional[list[str]], env: Optional[dict[str, str]]
) -> tuple[str, list[str], dict[str, str], list[str]]:
    """Normalize a docker server to the canonical (image, container_args, env) shape.

    Accepts either a full invocation (``command`` basename in docker/podman, ``args`` the
    ``run …`` line) or an already-bare image ref (``command`` = image, ``args`` = container
    args). Returns ``(image, container_args, env, warnings)``. Raises ``ValueError`` when no
    image can be found. Pure and deterministic — the same input always yields the same shape.
    """
    env = dict(env or {})
    warnings: list[str] = []
    tokens = list(args or [])
    # ``args`` can carry non-string items from a pasted/legacy JSON config (e.g. ["run", 123, …]);
    # the token-walk below calls string methods, so reject a malformed list as a ValueError rather
    # than letting an AttributeError escape. Callers treat ValueError as "skip/leave untouched" —
    # importantly the boot migration, so one bad stored row can't abort startup.
    if any(not isinstance(t, str) for t in tokens):
        raise ValueError("a docker server's args must all be strings")

    # Treat this as a full `docker run …` invocation only when the command actually invokes the
    # docker CLI (bare name or a filesystem path — see _is_docker_launcher) AND the args are a
    # recognized `run` invocation (see _docker_run_index). Otherwise the command IS an image ref
    # whose basename merely happens to be "docker" (the official `docker` image,
    # `ghcr.io/acme/docker`) with container args — preserve it rather than dropping it.
    run_idx = _docker_run_index(tokens) if _is_docker_launcher(command or "") else None
    if run_idx is None:
        image = (command or "").strip()
        if not image:
            raise ValueError("a docker server needs an image reference")
        return image, tokens, env, warnings

    # Leading global flags (before `run`) are dropped — they configure the CLI/daemon, not the
    # container. Most are inert, but a daemon/context selector (--context/-c/-H/--host) or a
    # config-dir selector (--config, which can carry registry creds) silently changes behavior,
    # so warn: the runner always uses mcpelevator's own daemon + docker config.
    pre_run = tokens[: run_idx - 1]
    if _pre_run_flag_present(pre_run, _DAEMON_SELECT_FLAGS):
        warnings.append(_DAEMON_WARNING)
    if _pre_run_flag_present(pre_run, _CONFIG_SELECT_FLAGS):
        warnings.append(_CONFIG_WARNING)

    # Full invocation: start after the `run` subcommand (leading global flags / `container` are
    # dropped — they configure the CLI/daemon, not the container), then token-walk the run flags.
    i = run_idx

    image: Optional[str] = None
    container_args: list[str] = []
    n = len(tokens)
    while i < n:
        tok = tokens[i]
        if tok == "--":  # explicit end of options: next token is the image
            i += 1
            if i < n:
                image = tokens[i]
                container_args = tokens[i + 1:]
            break
        if tok.startswith("-"):
            # Attached short form: `-eNAME` / `-eNAME=val` (docker allows `-e` with no space,
            # and reads `-eNAME` as `-e NAME`). Handle before the generic flag branches so the
            # variable isn't dropped. `-e` alone and `-e=…` fall through to the branches below.
            if tok.startswith("-e") and not tok.startswith(("--", "-e=")) and tok != "-e":
                _capture_env(tok[2:], env, warnings)
                i += 1
                continue
            if "=" in tok:  # inline value form, e.g. --env=VAR / --network=none / --memory=1g
                name, _, val = tok.partition("=")
                if name in ("-e", "--env"):
                    _capture_env(val, env, warnings)
                else:
                    warn = _dropped_flag_warning(name)
                    if warn:
                        warnings.append(warn)
                i += 1
                continue
            if tok in ("-e", "--env"):
                if i + 1 < n:
                    _capture_env(tokens[i + 1], env, warnings)
                    i += 2
                else:
                    i += 1
                continue
            if tok in ("-d", "--detach"):
                warnings.append("-d/--detach is incompatible with stdio and is ignored.")
                i += 1
                continue
            if tok in ("--privileged",):
                warnings.append("--privileged is dropped by the hardened docker runner.")
                i += 1
                continue
            if tok in _DOCKER_VALUE_FLAGS:
                # Skip the flag and its value; warn for the ones whose loss silently changes
                # behavior (mount, entrypoint, env-file, workdir, network, platform).
                warn = _dropped_flag_warning(tok)
                if warn:
                    warnings.append(warn)
                i += 2
                continue
            # A boolean flag (-i, -t, -it, --rm, --init, …); skip it. A few booleans still warn
            # when dropped changes intended behavior (e.g. --read-only weakens the rootfs).
            warn = _dropped_flag_warning(tok)
            if warn:
                warnings.append(warn)
            i += 1
            continue
        # First non-flag token is the image; everything after it is the container's args.
        image = tok
        container_args = tokens[i + 1:]
        break

    if not image:
        raise ValueError("a docker server's args must include an image reference")
    return image, container_args, env, warnings


def _validate_docker_env(env: dict[str, str]) -> None:
    """Reject env names that would break the docker runner's no-values-in-argv guarantee.

    The docker builder emits ``-e KEY`` (name only); a key containing ``=`` or whitespace
    would become ``-e KEY=value`` in the argv (leaking the value into ``ps``/``inspect``) or
    an invalid child-env name. A key that collides with the bridge's reserved docker
    connection vars (``DOCKER_HOST`` etc.) would pass the CONTROL daemon endpoint into the
    untrusted container (name-only ``-e`` reads it from the CLI's own env). Reject both at
    the boundary so they never persist."""
    for key in env:
        if "=" in key or any(c.isspace() for c in key):
            raise ValueError(f"invalid environment variable name {key!r} for a docker server")
        if is_reserved_docker_env(key):
            raise ValueError(
                f"{key!r} is reserved for the docker runner and can't be a container env var"
            )
        if is_forbidden_container_env(key):  # a Go proxy var (is_reserved handled just above)
            raise ValueError(
                f"{key!r} can't be a docker container env var: it would alter the docker CLI's own "
                f"HTTP proxy — use the docker CLI's `proxies` config to proxy launched containers"
            )


def _validate_docker_image(image: str) -> None:
    """Reject an image reference that could inject `docker run` options.

    ``build()`` emits the image as a positional after ``--`` (which neutralizes it), but a
    leading-dash image is invalid anyway and, on a legacy row without the ``--`` guard, would
    be parsed by docker as an extra option (``--volume=/:/host``, ``--privileged``, …) —
    bypassing every hardening flag. Reject it at the boundary so it can never persist."""
    if not image or image.startswith("-"):
        raise ValueError("a docker image reference can't be empty or start with '-'")


def _normalize_validate_docker(
    command: str, args: Optional[list[str]], env: Optional[dict[str, str]], *, name: str
) -> tuple[str, list[str], dict[str, str], list[str]]:
    """Shared docker canonicalization for ``create_server`` / ``update_server``: parse a pasted
    invocation to the canonical (image, container_args, env) shape, validate the image + env, and
    log the dropped-flag warnings. Returns ``(command, args, env, warnings)``. The callers own the
    parts that differ per path — the host-cwd reset, the ``warnings_sink`` surfacing (create), and
    the enabled-transition gate (create vs. the rollback-on-deny convert gate in update) — so this
    single seam keeps the two entry points from drifting on any future hardening check."""
    command, args, env, warnings = normalize_docker(command, args, env)
    _validate_docker_image(command)
    _validate_docker_env(env)
    for w in warnings:  # the hardened parser altered the invocation — surface it, don't do it silently
        logger.warning("docker server %r: %s", name, w)
    if warnings:
        # Not a warning itself — the remedy. A dropped option the operator really wants
        # (--network none, a pinned --user, …) can be restored deliberately via run_args.
        warnings.append(
            "To keep a dropped option intentionally, re-add it under the server's "
            "Docker run options."
        )
    return command, args, env, warnings


def normalize_run_args(runner: str, run_args: Optional[list]) -> list[str]:
    """Canonicalize a server's extra ``docker run`` options.

    They only mean anything to the docker runner, so they're forced empty for every
    other runner (keeping ``config_hash`` stable and a stray value from riding along on
    a conversion — same policy as OAuth on non-remote runners). For docker, the small
    forbidden set (detach, env flags, the reserved reaping label, a bare ``--``) is
    rejected so it never persists; see ``runners.docker.run_args_error``.
    """
    if runner != "docker":
        return []
    err = run_args_error(run_args)
    if err is not None:
        raise ValueError(err)
    return list(run_args or [])


def _require_docker_enabled(session: Session) -> None:
    """Gate the root-equivalent docker runner behind the opt-in ``docker_runner`` setting.

    Raised as ``ValueError`` so the API surfaces a 400. Enforced on the transition to
    *enabled* (create-with-enabled, enable, update-while-enabled); importing/creating a
    disabled docker server is always allowed so a paste can be reviewed first."""
    if not runtime_settings.docker_runner(session):
        raise ValueError(
            "Docker runner is disabled — enable it in Settings first (it is root-equivalent)."
        )


@lru_cache
def _config_hash_salt() -> bytes:
    """Random per-install salt keying ``config_hash``, persisted 0600 in the data dir
    (like the OAuth token store: secret material lives off the DB). Without this file a
    leaked anchor can't be dictionary-attacked for config secrets at all. Losing the
    file is harmless — the boot backfill just rehashes every row once under a fresh salt."""
    return secret_file(
        get_settings().data_dir / "config_hash.salt",
        lambda: secrets.token_bytes(32),
        lambda salt: len(salt) >= 16,
    )


def _hash_payload(server: Server) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "runner": server.runner,
        "command": server.command,
        "args": server.args,
        # Normalized so a pre-field row (NULL) hashes identically to an empty list —
        # the boot backfill must not see a value change where there is none.
        "run_args": list(server.run_args or []),
        "env": server.env,
        "cwd": server.cwd,
        "setup_script": server.setup_script or "",
        # The mcp<2 compatibility pin changes the launch argv (uvx runner), so a
        # toggle must restart the bridge. Normalized so a pre-column row (NULL)
        # hashes identically to False.
        "pin_mcp1": bool(server.pin_mcp1),
        "mcp_http": server.mcp_http,
        "rest_openapi": server.rest_openapi,
        # Per-tool policy (hidden tools, renames, descriptions) is applied inside the bridge
        # as one FastMCP transform, so it's part of the launch spec — a change must restart
        # the bridge to re-apply it. Normalized (sorted, deduped) so re-submitting the same
        # policy in a different order doesn't perturb the hash.
        "disabled_tools": normalize_disabled_tools(server.disabled_tools),
        "tool_overrides": normalize_tool_overrides(
            server.tool_overrides, server.disabled_tools or []
        ),
        # Rewriting the advertised schema dialect is applied by the same bridge
        # transform as the two fields above, so a toggle must restart the bridge.
        "normalize_schema_dialect": bool(server.normalize_schema_dialect),
        # How the bridge routes the stdio child's server-initiated requests (refuse vs one
        # request at a time) is decided when the bridge builds its proxy, so a toggle must
        # restart the bridge.
        "serialize_client_requests": bool(server.serialize_client_requests),
        # OAuth config drives how the bridge authenticates upstream, so it IS part
        # of the launch spec — a change must restart the bridge. (The tokens live in
        # a file store, not the row, so *authenticating* leaves the hash untouched.)
        # The client SECRET is deliberately NOT read here: it's a credential that
        # doesn't belong in the anchor at all, and the bridge doesn't consume it from the
        # spec anyway (it reads the DCR/static client_info from the token store, and a
        # secret change re-runs auth via the API which clears the tokens). The static
        # client is already tracked by the non-sensitive client_id below.
        "oauth": server.oauth,
        "oauth_scopes": server.oauth_scopes,
        "oauth_client_id": server.oauth_client_id,
        # auth_provider is intentionally excluded: it's enforced at the proxy
        # per-request, so changing it must NOT restart the bridge process.
    }
    # The repository checkout (app.runners.repo) decides what code runs, so it's launch
    # config — but present only when set: these keys are new, and adding them as blanks
    # would change every existing row's hash and bounce every bridge on upgrade.
    if server.tool_policies:
        payload["tool_policies"] = server.tool_policies
    if server.repo_url:
        payload["repo"] = {
            "url": server.repo_url,
            "ref": server.repo_ref or "",
            "post_clone_script": server.post_clone_script or "",
        }
    # A pasted/uploaded OpenAPI document is what the bridge serves. Same rule as above
    # (present only when set), and a digest: the hash input needn't carry megabytes.
    if server.openapi_document:
        payload["openapi_document"] = hashlib.sha256(server.openapi_document.encode()).hexdigest()
    # The bridge decides whether to tee the stdio child's stderr when it builds its
    # transport, so a toggle must restart it. Same rule (present only when on): a new key
    # must not rehash every existing row and bounce every bridge on upgrade.
    if server.attach_stderr_on_error:
        payload["attach_stderr_on_error"] = True
    # Same for a stored GraphQL schema.
    if server.graphql_schema:
        payload["graphql_schema"] = hashlib.sha256(server.graphql_schema.encode()).hexdigest()
    return payload


def _require_attachable_stderr(runner: str, serialize: bool, attach: bool) -> None:
    """Refuse ``attach_stderr_on_error`` where it could never do anything, rather than
    store a toggle that silently no-ops (issue #227). A failed call's stderr is only
    attributable while ONE request holds the stdio child (``serialize_client_requests``),
    and only a stdio child has a stderr: a remote/openapi/graphql upstream is reached over
    HTTP. An allowlist, so a new HTTP-backed runner is refused until it says otherwise."""
    if not attach:
        return
    if runner not in ("npx", "uvx", "command", "docker"):
        raise ValueError(
            "attach_stderr_on_error applies only to stdio runners (npx, uvx, command, docker)"
        )
    if not serialize:
        raise ValueError(
            "attach_stderr_on_error requires serialize_client_requests: only one request "
            "at a time makes the server's stderr attributable to a call"
        )


def _require_pinnable_uvx(command: str, args) -> None:
    """Refuse the mcp<2 pin where its placement in the argv is not certain.

    Enabling the toggle on a shape the runner can't safely pin (a ``uv`` launch
    with leading global options, or no run subcommand) would silently launch the
    original unpinned argv — the operator flips the recommended fix and nothing
    changes. Fail the save with the workable alternatives instead."""
    if pin_insert_index(command, list(args or [])) is None:
        raise ValueError(
            'the "Pin mcp SDK < 2" toggle cannot be placed in this uv invocation — '
            'rewrite the command as "uvx <package>", or lead the arguments with '
            '"tool run"/"run" (uv global options before the subcommand are not '
            'supported), or add --with "mcp<2" to the arguments yourself'
        )


def compute_hash(server: Server) -> str:
    return config_hash(_hash_payload(server), salt=_config_hash_salt())


def backfill_config_hashes(session: Session) -> int:
    """Recompute ``config_hash`` for stored servers so rows written by an older
    version (with a different hash-input shape — e.g. ``auth_provider`` was once
    included) are rehashed to the current shape. Without this, the first
    non-hash-affecting PATCH on an upgraded server would change the stored hash and
    trigger a spurious bridge restart. Idempotent — only writes rows whose hash
    actually changed. Returns how many were updated.

    Rows already carrying the current scheme tag (see ``config_hash_tag``) are
    trusted as-is — every config write recomputes the hash, so a current-scheme row
    can't be stale — which keeps steady-state boots from paying one scrypt
    derivation per stored server."""
    changed = 0
    salt = _config_hash_salt()
    for server in repo.list_servers(session):
        tag = config_hash_tag(_hash_payload(server), salt=salt)
        # `or ""`: a legacy/hand-edited row can hold NULL — treat it as stale, not a crash.
        if (server.config_hash or "").startswith(f"{tag}."):
            continue
        new_hash = compute_hash(server)
        if new_hash != server.config_hash:
            repo.set_config_hash(session, server.id, new_hash)
            changed += 1
    return changed


def _scrub_docker_env(env: dict[str, str]) -> dict[str, str]:
    """Drop env keys that ``_validate_docker_env`` would reject (malformed names, the bridge's
    reserved DOCKER_*/PATH connection vars, or a Go proxy var). Used by the boot migration,
    which can't raise on a legacy row the way create/update can."""
    return {
        k: v for k, v in env.items()
        if "=" not in k and not any(c.isspace() for c in k) and not is_forbidden_container_env(k)
    }


def normalize_docker_servers(session: Session) -> int:
    """Canonicalize legacy docker rows so enabling one is gated, hardened, and launches the
    right image.

    Two legacy shapes from a prior release (where the docker runner only raised):
    (1) ``runner="docker"`` rows stored verbatim (``command="docker"``, ``args=["run", …]``);
    (2) rows stored under a local-exec runner (``command``/``npx``/``uvx``) because the old
        ``_infer_runner`` matched only the literal ``"docker"`` — so ``command="/usr/local/bin/docker"``
        imports slipped through as generic passthrough servers that would bypass the docker gate +
        hardening. An enabled ``runner="npx"`` row with ``command="/usr/bin/docker"`` would otherwise
        never hit the ``sv.runner == "docker"`` reconcile gate and launch ungated with the full env.
    ANY local-exec row whose command is the docker CLI is converted — not only a recognized
    ``docker run`` (matching create/update, which reclassify on the launcher alone). A row like
    ``command="/usr/bin/docker", args=["compose", "run", …]`` isn't a supported ``docker run``, but
    leaving it as a ``command`` runner would let it talk to the daemon with the full environment
    while the gate is off; converting it to ``runner="docker"`` gates it (it then fails to launch a
    real image, which is correct — that shape was never a working MCP server).
    Both are re-normalized to the canonical (image, container_args, env) shape, converted to
    ``runner="docker"``, and have reserved/malformed env keys scrubbed. A row that's already
    canonical re-normalizes to itself (no write). Idempotent. Returns the count changed. A
    row that can't be parsed (no image) is left untouched — enabling it surfaces the error."""
    changed = 0
    for server in repo.list_servers(session):
        # Gate on the LAUNCHER alone (not a recognized `docker run`): a docker-CLI command with
        # any args must be routed through the gated runner, else it runs ungated as passthrough.
        is_docker_cmd = _is_docker_launcher(server.command or "")
        if server.runner == "docker":
            pass  # always re-normalize existing docker rows (idempotent for canonical ones)
        elif server.runner in LOCAL_EXEC_RUNNERS and is_docker_cmd:
            pass  # a docker-CLI command misclassified as a passthrough runner — convert + gate it
        else:
            continue
        try:
            image, args, env, _ = normalize_docker(server.command, server.args, server.env)
        except ValueError:
            continue
        env = _scrub_docker_env(env)
        if (
            server.runner != "docker"
            or image != server.command
            or args != list(server.args or [])
            or env != dict(server.env or {})
            or server.cwd is not None
        ):
            server.runner = "docker"
            server.command, server.args, server.env, server.cwd = image, args, env, None
            server.config_hash = compute_hash(server)
            repo.save_server(session, server)
            changed += 1
    return changed


_AUTH_PROVIDERS = {"inherit", "none", "bearer", "oauth"}


def normalize_auth_providers(session: Session) -> int:
    """Canonicalize stored ``auth_provider`` values from older versions (the old API
    schema accepted any ``str``): ``"Bearer"`` / ``"bearer "`` -> ``"bearer"``, and an
    unresolvable value -> ``"inherit"`` (the admin-controlled default). Without this,
    the dashboard/copy snippets advertise a usable endpoint while ``resolve()`` 403s
    the raw value on every ``/s/...`` request. Idempotent. Returns the count changed."""
    changed = 0
    for server in repo.list_servers(session):
        norm = (server.auth_provider or "").strip().lower()
        if norm not in _AUTH_PROVIDERS:
            norm = "inherit"
        if norm != server.auth_provider:
            repo.set_auth_provider(session, server.id, norm)
            changed += 1
    return changed


def normalize_reserved_slugs(session: Session) -> int:
    """Rename servers whose slug has since become reserved (e.g. ``summary``, which would
    shadow the static ``/api/health/summary`` route) via the standard creation-time
    disambiguation (``summary`` -> ``summary-2``). Without this a pre-existing row would
    be silently shadowed by the sibling literal route. Slug is excluded from
    ``config_hash``, so the rename never bounces a running bridge; the reconciler
    converges the routing key within one pass. Idempotent. Returns the count changed."""
    changed = 0
    for server in repo.list_servers(session):
        if server.slug not in _RESERVED_SLUGS:
            continue
        old = server.slug
        server.slug = _unique_slug(session, server.slug)
        repo.save_server(session, server)
        print(
            f"[mcpelevator] slug {old!r} is now reserved — "
            f"server {server.name!r} renamed to {server.slug!r}",
            flush=True,
        )
        changed += 1
    return changed


# Slugs that would collide with a sibling literal segment on the proxy/API routes and
# shadow it. A server slugged "summary" would capture GET /api/health/summary (the
# per-server-readiness aggregate for load balancers) so its own /api/health/{slug}
# could never be reached, and a load balancer would read that summary instead of the
# server's status. Reserved here so such a name is disambiguated (e.g. "summary" ->
# "summary-2") at creation. Note: "all" is NOT reserved — group endpoints live under
# their own /g/<name> prefix, so a server may be slugged "all" and served at /s/all.
_RESERVED_SLUGS = frozenset({"summary"})

# Registry writes were implicitly serialized when the sync service ran inline on the
# event loop; now that the API handlers run them in the threadpool (to keep the scrypt
# config_hash derivation off the loop) they can genuinely interleave, and the write
# paths are read-modify-write: ``_unique_slug`` is check-then-insert, and a concurrent
# partial PATCH could commit a hash computed from a snapshot that no longer describes
# the final row. One process-wide lock restores the old serialization — config writes
# are rare admin actions, so holding it across a ~70ms derivation is irrelevant.
# RLock because ``import_mcp_servers`` re-enters ``create_server``.
_write_lock = threading.RLock()


def _serialized_write(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        with _write_lock:
            return fn(*args, **kwargs)

    return wrapper


@contextmanager
def config_write_lock():
    """Public access to the process-wide config write lock so a sibling registry (the
    group registry, ``app.groups.registry``) can serialize its referential
    validate-then-write against server create/update/delete. Without it a server delete
    can land between a group write's ``validate_members`` and its commit, persisting a
    group that references a now-deleted server — which the startup validation would then
    refuse to boot on. The lock is an ``RLock``, so re-entering it (same thread) is safe."""
    with _write_lock:
        yield


def _unique_slug(session: Session, name: str) -> str:
    base = slugify(name)
    slug = base
    n = 2
    while slug in _RESERVED_SLUGS or repo.get_server_by_slug(session, slug) is not None:
        slug = f"{base}-{n}"
        n += 1
    return slug


def _validate_slug(session: Session, raw: str, *, current_id: str) -> str:
    """Normalize and validate an operator-chosen slug for an existing server.

    Unlike ``_unique_slug`` (which silently disambiguates at creation), an explicit
    rename must surface a conflict rather than guess: the operator picked this URL,
    so a reserved word or a slug already taken by *another* server is a hard error.
    Re-using the server's own current slug is a no-op and allowed.
    """
    slug = slugify(raw)
    if slug in _RESERVED_SLUGS:
        raise ValueError(f"slug {slug!r} is reserved")
    existing = repo.get_server_by_slug(session, slug)
    if existing is not None and existing.id != current_id:
        raise ValueError(f"slug {slug!r} is already in use")
    return slug


def normalize_idle_timeout(value: Any) -> Optional[int]:
    """Canonicalize a server's idle-quiescence override: ``None`` inherits the global
    ``idle_timeout_s`` setting, ``0`` pins the server always-on, a positive int is the
    window in seconds. bool is rejected explicitly (it's an int subclass, and ``true``
    silently storing as 1 second would be a surprising near-instant idle)."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"invalid idle_timeout_s: {value!r} (seconds, ≥ 0)")
    return value


def normalize_startup_timeout(value: Any, field: str = "start_timeout_s") -> Optional[int]:
    """Canonicalize a per-server startup deadline (``start_timeout_s`` or
    ``repo_build_timeout_s``): ``None`` inherits the instance default
    (MCPE_START_TIMEOUT_S / MCPE_REPO_BUILD_TIMEOUT_S), otherwise whole seconds from 1 to
    a day. bool is refused for the same reason as in :func:`normalize_idle_timeout`."""
    if value is None:
        return None
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or not 1 <= value <= MAX_STARTUP_TIMEOUT_S
    ):
        raise ValueError(
            f"invalid {field}: {value!r} (seconds, 1 to {MAX_STARTUP_TIMEOUT_S})"
        )
    return value


MAX_STARTUP_TIMEOUT_S = 86400

# Periodic health checks: a floor so a check can't hammer a server (or fork a shell)
# every second, and the same one-day ceiling as the startup deadlines.
MIN_HEALTH_CHECK_INTERVAL_S = 10
_HEALTH_CHECK_TOOL_MAX = 256
_HEALTH_CHECK_ARGUMENTS_MAX_BYTES = 16 * 1024
_HEALTH_CHECK_COMMAND_MAX = 16 * 1024


def normalize_health_check(
    runner: str,
    tool: Any,
    arguments: Any,
    command: Any,
    interval_s: Any,
) -> tuple[Optional[str], Optional[dict], Optional[str], Optional[int]]:
    """Canonicalize a server's health check (issue #225) to
    ``(tool, arguments, command, interval_s)``, all None when there is no check.

    Two forms, one per server: a tool call through the bridge (any runner but the
    built-in one, whose tools authorize as the caller and so can't be called by the
    supervisor), or a shell command (npx/uvx/command only — it runs on this host like
    the setup script, which a container or a remote URL has none of). Blank tool/command
    read as unset; arguments belong to a tool check; the interval needs a check and
    sits between :data:`MIN_HEALTH_CHECK_INTERVAL_S` and a day."""
    if tool is not None and not isinstance(tool, str):
        raise ValueError("health_check_tool must be a tool name")
    if command is not None and not isinstance(command, str):
        raise ValueError("health_check_command must be a shell command")
    tool = (tool or "").strip() or None
    command = command if command is not None and command.strip() else None
    if tool is not None and command is not None:
        raise ValueError(
            "a health check is a tool call or a shell command, not both — "
            "set health_check_tool or health_check_command"
        )
    if tool is not None:
        if runner == BUILTIN_RUNNER:
            raise ValueError("the built-in mcpelevator server has no health check")
        if len(tool) > _HEALTH_CHECK_TOOL_MAX:
            raise ValueError("health_check_tool is too long")
    if command is not None:
        if runner == "docker":
            raise ValueError(
                "Health check commands are not supported for Docker servers; "
                "use a tool health check (health_check_tool) instead."
            )
        if runner not in LOCAL_EXEC_RUNNERS:
            raise ValueError(
                "Health check commands are supported only by the npx, uvx, and command "
                "local runners; use a tool health check (health_check_tool) instead."
            )
        if len(command) > _HEALTH_CHECK_COMMAND_MAX:
            raise ValueError("health_check_command is too long")
    if arguments is not None and not isinstance(arguments, dict):
        raise ValueError("health_check_arguments must be a JSON object")
    if arguments:
        if tool is None:
            raise ValueError("health_check_arguments needs a health_check_tool")
        try:
            encoded = json.dumps(arguments)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"health_check_arguments is not JSON: {exc}") from None
        if len(encoded.encode()) > _HEALTH_CHECK_ARGUMENTS_MAX_BYTES:
            raise ValueError(
                f"health_check_arguments is too large "
                f"(max {_HEALTH_CHECK_ARGUMENTS_MAX_BYTES} bytes)"
            )
        arguments = dict(arguments)
    else:
        arguments = None
    if interval_s is not None:
        if (
            isinstance(interval_s, bool)
            or not isinstance(interval_s, int)
            or not MIN_HEALTH_CHECK_INTERVAL_S <= interval_s <= MAX_STARTUP_TIMEOUT_S
        ):
            raise ValueError(
                f"invalid health_check_interval_s: {interval_s!r} "
                f"(seconds, {MIN_HEALTH_CHECK_INTERVAL_S} to {MAX_STARTUP_TIMEOUT_S})"
            )
        if tool is None and command is None:
            raise ValueError(
                "health_check_interval_s needs a health check "
                "(health_check_tool or health_check_command)"
            )
    return tool, arguments, command, interval_s


def normalize_disabled_tools(value: Any) -> list[str]:
    """Canonicalize the per-server hide list: non-empty tool names, de-duplicated and
    SORTED so the stored value (and thus config_hash) is order-independent — reordering the
    same set must not bounce the bridge. ``None`` (a pre-field row, or a PATCH that omits
    it) reads as ``[]`` = expose everything.

    Names are kept EXACTLY as given. An MCP tool name is an unconstrained string, so one
    may legitimately carry surrounding whitespace — and such a name is precisely the sort an
    operator reaches for this feature to deal with. Trimming it here would rewrite the
    identity, the bridge would never match the real tool, and hiding it would silently do
    nothing. Same rule as ``normalize_tool_overrides`` keys, which must agree with these."""
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError("disabled_tools must be a list of tool names")
    names: list[str] = []
    for item in value:
        if not isinstance(item, str):
            raise ValueError("disabled_tools must be a list of tool names")
        if item and item not in names:
            names.append(item)
    return sorted(names)


# A renamed tool has to be addressable everywhere the name travels: an MCP tool name, a
# REST path segment (``/rest/<tool>``), a group-hub namespaced name (``<slug>_<tool>``), and
# a function name in the model's tool list — where mainstream providers cap at 64 chars and
# this character class. Renaming is normally used to SHORTEN an unwieldy name anyway.
_TOOL_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")

# A replacement description is prose a model reads on every tools/list, and the whole
# launch spec (this map included) is handed to the bridge in ONE environment variable —
# past the kernel's per-string exec limit the process can't start at all, which would take
# an enabled server offline. Generous for any real description; a novel here would blow the
# model's context anyway, which is the opposite of what this feature is for.
_TOOL_DESCRIPTION_MAX = 4096

# ...and a ceiling on the WHOLE map, because the per-field cap alone doesn't bound it:
# enough maximum-length descriptions (or one absurd upstream-name key) reach the same exec
# limit by accumulation. One invariant covers entry count, key length and value length at
# once. Half the typical 128 KiB limit, leaving room for the rest of the spec.
_TOOL_OVERRIDES_MAX_BYTES = 64 * 1024

# Extra names one tool answers calls to (``aliases``); enough for a few renames' history.
_TOOL_ALIASES_MAX = 16


def _valid_tool_name(name: str) -> bool:
    # `.` and `..` match the charset but are dot-segments: a client resolves `/rest/.` away
    # before the request is sent, so the tool would be advertised at a path that can't
    # reach it.
    return name not in {".", ".."} and bool(_TOOL_NAME_RE.match(name))


def normalize_tool_overrides(
    value: Any, disabled: Any = ()
) -> dict[str, dict[str, Any]]:
    """Canonicalize the per-server tool overrides (issue #112): a map of UPSTREAM tool name
    -> ``{"name": …, "description": …}``, either field optional.

    Keyed by the upstream name because that's the stable identity — the operator is
    relabelling a tool, not defining a new one, so an override survives being re-renamed
    and a rename never orphans its own description.

    Entries are trimmed, empty fields dropped, no-op entries (nothing left to apply)
    removed, and keys SORTED, so the stored value — and thus ``config_hash`` — depends only
    on what will actually be applied: re-submitting the same overrides in a different order
    must not bounce the bridge. ``None`` (a pre-field row, or a PATCH that omits it) reads
    as ``{}`` = serve every tool exactly as the upstream declares it.

    Rename targets are validated for shape and for collisions WITH EACH OTHER; a rename onto
    a tool that isn't itself overridden can't be caught here (the upstream tool list isn't
    known at write time, and is stale or absent while the server is stopped), so the UI
    warns against the live list instead.

    The 64-char cap is on the tool name itself. Group exposure namespaces it further
    (``<slug>_<tool>``), which can push a long name past a provider's function-name limit —
    but that's a property of group namespacing that applies equally to un-renamed upstream
    names, so it isn't charged to renaming here; renaming is in fact the tool an operator
    has for SHORTENING such a name.
    """
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError("tool_overrides must be a map of tool name -> override")
    overrides: dict[str, dict[str, Any]] = {}
    # A HIDDEN tool exposes no name, so its own rename never applies: it neither claims a
    # target nor collides with anything. Keeping a hidden tool's saved labels must not block
    # an unrelated rename (the bridge skips disabled configs when reserving names).
    hidden = set(normalize_disabled_tools(list(disabled)))
    renamed_to: dict[str, str] = {}  # new name -> the EXPOSED upstream tool claiming it
    for key, override in value.items():
        if not isinstance(key, str) or not key:
            raise ValueError("tool_overrides keys must be non-empty tool names")
        # The key is the upstream tool's IDENTITY, kept exactly as given — see
        # normalize_disabled_tools. (Distinct keys can't collide, so there's nothing to
        # de-duplicate; only the VALUES below are operator prose worth trimming.)
        tool = key
        if not isinstance(override, dict):
            raise ValueError(f"tool_overrides[{tool!r}] must be an override object")
        unknown = set(override) - {"name", "description", "aliases"}
        if unknown:
            # Silently dropping an unknown member would turn a typo ("desc") into an
            # override that appears saved and does nothing.
            raise ValueError(
                f"tool_overrides[{tool!r}] has unknown field(s): {', '.join(sorted(unknown))}"
            )
        entry: dict[str, Any] = {}
        for field_name in ("name", "description"):
            field = override.get(field_name)
            if field is None:
                continue
            if not isinstance(field, str):
                raise ValueError(f"tool_overrides[{tool!r}].{field_name} must be a string")
            field = field.strip()
            if field_name == "description" and len(field) > _TOOL_DESCRIPTION_MAX:
                raise ValueError(
                    f"tool_overrides[{tool!r}].description is too long "
                    f"(max {_TOOL_DESCRIPTION_MAX} characters)"
                )
            if field:
                entry[field_name] = field
        # Renaming a tool to the name it already has is not a rename. Canonicalize it away
        # so it's exactly equivalent to leaving the field blank: otherwise it would be
        # stored and hashed (restarting the bridge to apply nothing), and — once its tool
        # went stale — would hold its own name against an unrelated tool renaming onto it.
        if entry.get("name") == tool:
            del entry["name"]
        name = entry.get("name")
        if name is not None:
            if not _valid_tool_name(name):
                raise ValueError(
                    f"invalid tool name {name!r}: use up to 64 letters, digits, '_', '.' or '-'"
                )
            if tool not in hidden:
                if name in renamed_to:
                    raise ValueError(
                        f"tools {renamed_to[name]!r} and {tool!r} are both renamed to {name!r}"
                    )
                renamed_to[name] = tool
        aliases = _normalize_aliases(tool, override.get("aliases"), entry.get("name"))
        if aliases:
            entry["aliases"] = aliases
        # Nothing left after trimming = no override at all. Dropping it keeps a cleared
        # field out of the row (and out of the hash) instead of storing an empty shell.
        if entry:
            overrides[tool] = entry
    # A rename must not land on another OVERRIDDEN tool's upstream name. That tool exists
    # (it's being overridden), so the bridge refuses the rename rather than shadow it — and
    # a policy the bridge silently won't apply is worse than a clear error here. This
    # includes chains (`a`->`b` while `b`->`c`): the bridge decides occupancy from the LIVE
    # upstream names, where `b` is still `b`, so the chain would no-op.
    #
    # A HIDDEN tool is exempt: it exposes no name, so it holds none against a rename, and
    # the bridge applies that combination. It stays exempt even when it keeps labels of its
    # own — an operator shouldn't have to delete a hidden tool's saved description to rename
    # something onto its freed name.
    for name, tool in renamed_to.items():
        # Only a tool that is EXPOSED and being RENAMED contests a name here. A key with
        # labels but no rename is not evidence its tool still exists — override keys are
        # explicitly allowed to go stale — and the bridge decides occupancy from the live
        # list anyway, so refusing on that basis would force an operator to discard a
        # temporarily-absent tool's saved policy to use an otherwise free name.
        other = overrides.get(name)
        if other is not None and "name" in other and name not in hidden:
            raise ValueError(f"renaming {tool!r} to {name!r} would collide with that tool")
    # An alias is one more name its tool answers calls to, so it may not be a name some
    # OTHER tool answers to: another tool's alias, rename target or upstream name (an
    # overridden or hidden key is a tool known to exist). The bridge also lets a live tool
    # of that name win at call time, for upstream tools this write can't see.
    aliased: dict[str, str] = {}
    for tool, entry in overrides.items():
        for alias in entry.get("aliases", ()):
            owner = (
                aliased.get(alias)
                or renamed_to.get(alias)
                or (alias if alias in overrides or alias in hidden else None)
            )
            if owner is not None and owner != tool:
                raise ValueError(
                    f"alias {alias!r} of {tool!r} is already the name of tool {owner!r}"
                )
            aliased[alias] = tool
    result = {tool: overrides[tool] for tool in sorted(overrides)}
    # Bound what actually ships to the bridge, not just its parts.
    size = len(json.dumps(result, separators=(",", ":")).encode())
    if size > _TOOL_OVERRIDES_MAX_BYTES:
        raise ValueError(
            f"tool_overrides is too large ({size} bytes; "
            f"max {_TOOL_OVERRIDES_MAX_BYTES})"
        )
    return result


def _normalize_aliases(tool: str, value: Any, renamed: str | None) -> list[str]:
    """One tool's ``aliases``: trimmed, de-duplicated, sorted. Its exposed name is never
    an alias, and neither is its upstream name unless it's renamed (then the alias keeps
    the old name answering)."""
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError(f"tool_overrides[{tool!r}].aliases must be a list of names")
    exposed = renamed or tool
    names: set[str] = set()
    for item in value:
        if not isinstance(item, str):
            raise ValueError(f"tool_overrides[{tool!r}].aliases must be a list of names")
        alias = item.strip()
        if not alias or alias == exposed:
            continue
        if not _valid_tool_name(alias):
            raise ValueError(
                f"invalid alias {alias!r}: use up to 64 letters, digits, '_', '.' or '-'"
            )
        names.add(alias)
    if len(names) > _TOOL_ALIASES_MAX:
        raise ValueError(f"tool_overrides[{tool!r}] has more than {_TOOL_ALIASES_MAX} aliases")
    return sorted(names)


def _normalize_setup_script(runner: str, setup_script: str) -> str:
    if not setup_script.strip():
        return ""
    if runner == "docker":
        raise ValueError("Setup scripts are not supported for Docker servers; add setup to the Docker image.")
    if runner not in LOCAL_EXEC_RUNNERS:
        raise ValueError("Setup scripts are supported only by the npx, uvx, and command local runners.")
    return setup_script


def _normalize_repo_fields(
    runner: str, repo_url: str, repo_ref: str, post_clone_script: str
) -> tuple[str, str, str]:
    """Canonicalize a server's repository checkout (app.runners.repo). Blank url clears all
    three; a url on a non-local runner is refused (a container or a remote URL has no host
    checkout to run in)."""
    repo_url, repo_ref = normalize_repo(repo_url, repo_ref)
    if not repo_url:
        if post_clone_script.strip():
            raise ValueError("a post-clone script needs a repository URL")
        return "", "", ""
    if runner not in LOCAL_EXEC_RUNNERS:
        raise ValueError(
            "Repositories are supported only by the npx, uvx, and command local runners."
        )
    return repo_url, repo_ref, post_clone_script if post_clone_script.strip() else ""


def scripts_invoke_docker(runner: str, *scripts: Optional[str]) -> bool:
    """``setup_script_invokes_docker`` over every shell script a server runs on the host
    (its setup script, its repository's post-clone script, its health check command)."""
    return any(setup_script_invokes_docker(runner, script) for script in scripts)


def _require_launchable_spec(server: Server) -> None:
    """Refuse a config the bridge could never be exec'd with.

    The whole launch spec goes to the bridge in one environment variable; past the kernel's
    per-string limit the process can't start at all. Checking only at start time would be
    too late: the reconciler stops the healthy bridge BEFORE starting its replacement, so an
    accepted-but-unlaunchable config takes the endpoint offline and stays persisted until
    someone edits it back. Refusing the write turns that outage into a 400. Uses the same
    payload builder the supervisor does, so the two can't drift."""
    payload = bridge_payload(
        build_spec(server), server.name, mcp_http=server.mcp_http, rest_openapi=server.rest_openapi
    )
    size = oversize(serialize(payload))
    if size is not None:
        raise ValueError(
            f"this configuration is too large to launch "
            f"({size} bytes; max {BRIDGE_SPEC_MAX_BYTES}) — "
            f"shorten the env, setup script, or tool overrides"
        )


def published_server(session, *, server_id, title, owner_id, blueprint, revision):
    """Build the desired row under the caller's serialized publication transaction."""
    server = Server(
        id=server_id, slug=_unique_slug(session, title), name=title,
        runner="publication", command=revision, source=blueprint, args=[], env={},
        owner_id=owner_id, auth_provider="bearer", enabled=False,
    )
    server.config_hash = compute_hash(server)
    return server


def effective_runner(runner: str, command: str) -> str:
    if runner in LOCAL_EXEC_RUNNERS and _is_docker_launcher(command):
        return "docker"
    return runner


@_serialized_write
def create_server(session: Session, **fields) -> Server:
    return repo.create_server(session, prepare_server(session, **fields))


def prepare_server(
    session: Session,
    *,
    name: str,
    runner: str,
    command: str,
    args: Optional[list[str]] = None,
    run_args: Optional[list[str]] = None,
    env: Optional[dict[str, str]] = None,
    secret_env: Optional[list[str]] = None,
    cwd: Optional[str] = None,
    setup_script: str = "",
    repo_url: str = "",
    repo_ref: str = "",
    post_clone_script: str = "",
    openapi_document: str = "",
    graphql_schema: str = "",
    pin_mcp1: bool = False,
    mcp_http: bool = True,
    rest_openapi: bool = False,
    disabled_tools: Optional[list[str]] = None,
    tool_overrides: Optional[dict[str, dict[str, str]]] = None,
    normalize_schema_dialect: bool = False,
    serialize_client_requests: bool = False,
    attach_stderr_on_error: bool = False,
    auth_provider: str = "inherit",
    oauth: bool = False,
    oauth_scopes: str = "",
    oauth_client_id: Optional[str] = None,
    oauth_client_secret: Optional[str] = None,
    oauth_client_mode: str = "inherit",
    idle_timeout_s: Optional[int] = None,
    start_timeout_s: Optional[int] = None,
    repo_build_timeout_s: Optional[int] = None,
    health_check_tool: Optional[str] = None,
    health_check_arguments: Optional[dict] = None,
    health_check_command: Optional[str] = None,
    health_check_interval_s: Optional[int] = None,
    enabled: bool = False,
    source: str = "manual",
    owner_id: Optional[str] = None,
    inherited_tool_policies: Optional[list[dict[str, Any]]] = None,
    warnings_sink: Optional[list[str]] = None,
    required_env: list[str] | None = None,
) -> Server:
    """Validate a Server without saving it. Rebuild inside the lock before writing."""
    if runner not in RUNNERS:
        raise ValueError(f"unknown runner {runner!r}; must be one of {RUNNERS}")
    if not command.strip() and not (runner == "openapi" and (openapi_document or "").strip()):
        raise ValueError("command is required")
    # A local-exec runner (npx/uvx/command) pointed at the docker CLI IS the docker runner —
    # route it through the docker machinery (normalize + validate + gate + hardening +
    # minimal_env) so it can't launch containers ungated/unhardened with the full control-plane
    # env (choosing a different runner string must not sidestep the root-equivalent gate).
    runner = effective_runner(runner, command)
    if enabled and local_exec_invokes_docker(runner, command, args):
        raise ValueError("Docker CLI invocations require the docker runner")
    setup_script = _normalize_setup_script(runner, setup_script)
    repo_url, repo_ref, post_clone_script = _normalize_repo_fields(
        runner, repo_url, repo_ref, post_clone_script
    )
    (
        health_check_tool,
        health_check_arguments,
        health_check_command,
        health_check_interval_s,
    ) = normalize_health_check(
        runner,
        health_check_tool,
        health_check_arguments,
        health_check_command,
        health_check_interval_s,
    )
    if enabled and scripts_invoke_docker(
        runner, setup_script, post_clone_script, health_check_command
    ):
        raise ValueError("Docker CLI invocations require the docker runner")
    # A remote server reuses command/args for the upstream URL + transport; canonicalize
    # them up front so the persisted row (and config_hash) is deterministic. There is no
    # local process, so a working directory is meaningless — drop it.
    if runner == "remote":
        command, args = normalize_remote(command, args)
        cwd = None
    elif runner == "openapi":
        command, args, openapi_document = normalize_openapi(command, args, openapi_document)
        cwd = None
    elif runner == "graphql":
        command, args, graphql_schema = normalize_graphql(command, args, graphql_schema)
        cwd = None
    if runner != "openapi":
        openapi_document = ""
    if runner != "graphql":
        graphql_schema = ""
    # OAuth applies only to remote; normalize (and force-off elsewhere) before hashing.
    oauth, oauth_scopes, oauth_client_id, oauth_client_secret = normalize_oauth(
        runner, oauth, oauth_scopes, oauth_client_id, oauth_client_secret
    )
    oauth_client_mode = normalize_oauth_client_mode(runner, oauth, oauth_client_mode)
    # A docker server is stored in canonical (image, container_args, env) shape; a pasted
    # `docker run …` invocation is parsed down to it. The gate bites only when the server
    # is created already enabled — a disabled import stays reviewable.
    if runner == "docker":
        command, args, env, warnings = _normalize_validate_docker(command, args, env, name=name)
        cwd = None  # a container has its own filesystem; a host cwd is meaningless
        if warnings_sink is not None:  # let callers (import) surface these to the operator, not just logs
            warnings_sink.extend(warnings)
        if enabled:
            _require_docker_enabled(session)
    # Extra `docker run` options: validated for docker, forced empty elsewhere.
    run_args = normalize_run_args(runner, run_args)
    # The mcp<2 compatibility pin is a uvx launch-argv concern; forced off for every
    # other runner (after the docker reclassify above) so a conversion can't carry it,
    # and refused outright where the pin has no certain placement — a toggle that
    # silently no-ops would send the operator in circles.
    pin_mcp1 = bool(pin_mcp1) and runner == "uvx"
    if pin_mcp1:
        _require_pinnable_uvx(command, args)
    idle_timeout_s = normalize_idle_timeout(idle_timeout_s)
    start_timeout_s = normalize_startup_timeout(start_timeout_s, "start_timeout_s")
    repo_build_timeout_s = normalize_startup_timeout(repo_build_timeout_s, "repo_build_timeout_s")
    disabled_tools = normalize_disabled_tools(disabled_tools)
    tool_overrides = normalize_tool_overrides(tool_overrides, disabled_tools)
    # After the docker reclassify above, so a docker-launching `command` is judged as docker.
    _require_attachable_stderr(
        runner, bool(serialize_client_requests), bool(attach_stderr_on_error)
    )
    # Last, after docker normalization may have moved `-e K=V` values out of the args.
    env = sealed.resolve(
        {}, dict(env or {}), secret=set(secret_env or [])
    )

    server = Server(
        id=new_id(),
        slug=_unique_slug(session, name),
        name=name.strip() or "server",
        runner=runner,
        command=command.strip(),
        args=list(args or []),
        run_args=run_args,
        env=env,
        required_env=required_env,
        cwd=cwd,
        setup_script=setup_script,
        repo_url=repo_url,
        repo_ref=repo_ref,
        post_clone_script=post_clone_script,
        openapi_document=openapi_document,
        graphql_schema=graphql_schema,
        pin_mcp1=pin_mcp1,
        mcp_http=mcp_http,
        rest_openapi=rest_openapi,
        disabled_tools=disabled_tools,
        tool_overrides=tool_overrides,
        tool_policies=deepcopy(inherited_tool_policies),
        normalize_schema_dialect=bool(normalize_schema_dialect),
        serialize_client_requests=bool(serialize_client_requests),
        attach_stderr_on_error=bool(attach_stderr_on_error),
        auth_provider=auth_provider,
        oauth=oauth,
        oauth_scopes=oauth_scopes,
        oauth_client_id=oauth_client_id,
        oauth_client_secret=oauth_client_secret,
        oauth_client_mode=oauth_client_mode,
        idle_timeout_s=idle_timeout_s,
        start_timeout_s=start_timeout_s,
        repo_build_timeout_s=repo_build_timeout_s,
        health_check_tool=health_check_tool,
        health_check_arguments=health_check_arguments,
        health_check_command=health_check_command,
        health_check_interval_s=health_check_interval_s,
        enabled=enabled,
        source=source,
        # Ownership is identity, not launch config: outside config_hash by
        # construction (_hash_payload never includes it), so reassigning an owner
        # can never bounce a running bridge.
        owner_id=owner_id,
    )
    server.config_hash = compute_hash(server)
    # Same gate as update_server: a config the bridge could never be exec'd with is
    # refused here rather than deterministically failing activation later.
    _require_launchable_spec(server)
    return server


_MUTABLE_FIELDS = {
    "name",
    "runner",
    "command",
    "args",
    "run_args",
    "env",
    "cwd",
    "setup_script",
    "repo_url",
    "repo_ref",
    "post_clone_script",
    "openapi_document",
    "graphql_schema",
    "pin_mcp1",
    "mcp_http",
    "rest_openapi",
    "disabled_tools",
    "tool_overrides",
    "normalize_schema_dialect",
    "serialize_client_requests",
    "attach_stderr_on_error",
    "auth_provider",
    "oauth",
    "oauth_scopes",
    "oauth_client_id",
    "oauth_client_secret",
    # Sign-in concern only, like idle_timeout_s: outside config_hash, no restart.
    "oauth_client_mode",
    # Like auth_provider, idle_timeout_s is enforced outside the bridge (by the
    # supervisor), so it's mutable without entering config_hash — no restart on change.
    "idle_timeout_s",
    # Startup deadlines: read by the supervisor when an activation starts, outside
    # config_hash — a change applies from the next start and never bounces a bridge.
    "start_timeout_s",
    "repo_build_timeout_s",
    # Health check: run by the supervisor at readiness and on its own interval, outside
    # config_hash — a change applies from the next activation or periodic check.
    "health_check_tool",
    "health_check_arguments",
    "health_check_command",
    "health_check_interval_s",
}


# The built-in control-plane server (app.control_mcp). Its launch spec is derived by
# its runner, never stored, so only exposure, tool policy, naming, auth and idle are
# the operator's to edit, the same fields any server exposes beyond its launch line.
# REST is left out: the bridge's REST surface calls its proxy in-process, so the
# caller's Authorization never reaches /api/mcp and every tool would 401.
_BUILTIN_EDITABLE = {
    "name",
    "mcp_http",
    "disabled_tools",
    "tool_overrides",
    "normalize_schema_dialect",
    "auth_provider",
    "idle_timeout_s",
}


def get_builtin(session: Session) -> Optional[Server]:
    """The built-in mcpelevator server row, or None before it is provisioned."""
    return session.exec(select(Server).where(Server.runner == BUILTIN_RUNNER)).first()


@_serialized_write
def ensure_builtin(session: Session) -> Optional[Server]:
    """Provision the built-in mcpelevator server on boot when it's missing. Every
    install, fresh or upgraded, gets exactly one. Enabled, behind ``bearer`` so a
    client needs a token even when control-plane auth is off. Returns the new row,
    or None when it already exists (turning it off is ``enabled``, not deletion)."""
    if get_builtin(session) is not None:
        return None
    server = Server(
        id=new_id(),
        slug=_unique_slug(session, BUILTIN_RUNNER),
        name="mcpelevator",
        runner=BUILTIN_RUNNER,
        command="",
        args=[],
        env={},
        auth_provider="bearer",
        enabled=True,
        source="builtin",
    )
    server.config_hash = compute_hash(server)
    return repo.create_server(session, server)


def _require_builtin_editable(server: Server, changes: dict[str, Any]) -> None:
    """Refuse a change to the built-in server's derived launch spec. An unchanged value
    passes (the edit form sends every field back), with empty/None/False alike."""
    for key, value in changes.items():
        if key in _MUTABLE_FIELDS and key not in _BUILTIN_EDITABLE:
            if (value or None) != (getattr(server, key) or None):
                raise ValueError(f"{key} can't be changed on the built-in mcpelevator server")
    if "auth_provider" in changes and changes["auth_provider"] not in ("none", "bearer", "oauth"):
        # /api/mcp authorizes each call as a User: a control credential, or an OAuth
        # access token whose Linked identity names one (app.auth.oauth refuses any
        # other). "inherit" is refused: the gate must not move when the default does.
        raise ValueError("the built-in mcpelevator server supports none, bearer or oauth auth")


# Where a server sends its headers. For an editor who can't run code on this box, moving
# any of these is the one edit that still needs the hidden values typed in again
# (app.sealed.resolve): otherwise they could point an admin-provisioned key at their host.
_DESTINATION_FIELDS = ("runner", "command", "args", "openapi_document")


def _destination(server: Server, stored_env: dict[str, str] | None = None) -> tuple:
    """Where ``server`` sends its headers: the destination fields plus EVERY header named
    ``Host`` in any case, since headers keep each spelling and send them all. With
    ``stored_env``, a ``Host`` sent back as "<hidden>" reads as the value stored under it."""
    stored_env = stored_env or {}
    hosts = tuple(sorted(
        (key, stored_env.get(key) if value == sealed.HIDDEN else value)
        for key, value in (server.env or {}).items()
        if key.lower() == "host"
    ))
    return (*((getattr(server, f) or None) for f in _DESTINATION_FIELDS), hosts)


@_serialized_write
def update_server(
    session: Session,
    server_id: str,
    changes: dict[str, Any],
    *,
    editor_runs_code: bool = False,
) -> Server:
    server = repo.get_server(session, server_id)
    if server is None:
        raise KeyError(server_id)
    # The API handler pre-reads this row (for its OAuth signature) BEFORE entering the
    # lock, priming the request session's identity map — so a concurrent PATCH committed
    # while we waited would otherwise be invisible here, and the merge + config_hash
    # below would run on a stale snapshot that no longer describes the final row.
    # Re-read from the DB now that we hold the write lock.
    session.refresh(server)
    before = {key: getattr(server, key) for key in _MUTABLE_FIELDS | {"slug"}}
    if server.runner == "publication":
        for field in ("runner", "command", "args", "env", "cwd", "setup_script", "repo_url"):
            if field in changes and changes[field] != getattr(server, field):
                raise ValueError("A published Server's launch definition changes through blueprint preview")
    elif changes.get("runner") == "publication":
        raise ValueError("Create a published Server through blueprint preview")
    if server.runner == BUILTIN_RUNNER:
        _require_builtin_editable(server, changes)
    elif changes.get("runner") == BUILTIN_RUNNER:
        raise ValueError("the built-in mcpelevator runner can't be assigned to a server")
    # Pre-edit runner: converting a NON-docker server INTO a docker one newly grants the
    # root-equivalent runner, so it must be gated like create/enable. Merely editing a row that
    # was ALREADY docker is not gated (so a broken image/env can be fixed while the runner is
    # off). Captured before the mutation/reclassify below changes server.runner.
    was_docker = server.runner == "docker"
    # The locked-env baselines (app.sealed.resolve): what's stored, and where the server
    # sends it, before this change.
    if not server.account_profile_env:
        server.account_profile_env = profile_key(server)
    env_before = dict(server.env or {})
    destination_before = _destination(server)
    # slug is identity/routing, not launch config: validated separately and excluded
    # from config_hash, so a rename re-routes the proxy without bouncing the bridge.
    if "slug" in changes:
        server.slug = _validate_slug(session, changes["slug"], current_id=server.id)
    for key, value in changes.items():
        if key in _MUTABLE_FIELDS:
            setattr(server, key, value)
    if server.runner not in (*RUNNERS, BUILTIN_RUNNER, "publication"):
        raise ValueError(f"unknown runner {server.runner!r}")
    # A local-exec runner (npx/uvx/command) pointed at the docker CLI IS the docker runner (see
    # create) — reclassify so it can't launch containers ungated/unhardened via passthrough.
    if server.runner in LOCAL_EXEC_RUNNERS and _is_docker_launcher(server.command):
        server.runner = "docker"
    elif server.enabled and local_exec_invokes_docker(
            server.runner, server.command, server.args):
        # The tracked ORM row is already mutated above, but this branch raises before any query
        # autoflushes it, so the edits are still purely in-memory. Expire (not rollback) discards
        # just this instance's staged edits — so the DENIED change can't be flushed by a later
        # commit on this session — without tearing down unrelated work in the same transaction.
        session.expire(server)
        raise ValueError("Docker CLI invocations require the docker runner")
    if (
        "repo_url" in changes
        and not (changes["repo_url"] or "").strip()
        and "post_clone_script" not in changes
    ):
        # Dropping the repository drops its build steps with it; a script the same change
        # supplies explicitly is still refused below (a post-clone script needs a repo).
        server.post_clone_script = ""
    try:
        server.setup_script = _normalize_setup_script(server.runner, server.setup_script or "")
        server.repo_url, server.repo_ref, server.post_clone_script = _normalize_repo_fields(
            server.runner,
            server.repo_url or "",
            server.repo_ref or "",
            server.post_clone_script or "",
        )
    except ValueError:
        session.rollback()
        raise
    try:
        (
            server.health_check_tool,
            server.health_check_arguments,
            server.health_check_command,
            server.health_check_interval_s,
        ) = normalize_health_check(
            server.runner,
            server.health_check_tool,
            server.health_check_arguments,
            server.health_check_command,
            server.health_check_interval_s,
        )
    except ValueError:
        session.rollback()
        raise
    if server.enabled and scripts_invoke_docker(
            server.runner, server.setup_script, server.post_clone_script,
            server.health_check_command):
        session.expire(server)  # raises before any autoflush — discard just this instance's edits
        raise ValueError("Docker CLI invocations require the docker runner")
    # A rejected launch line rolls back like every other refused edit above, so a caller
    # that keeps the session can't commit half of it later.
    try:
        if server.runner == "remote":
            server.command, server.args = normalize_remote(server.command, server.args)
            # Converting a local server to remote: PATCH drops the form's cwd:null, so clear
            # the stale working directory here (remote has no process) to keep the row canonical.
            server.cwd = None
        elif server.runner == "openapi":
            server.command, server.args, server.openapi_document = normalize_openapi(
                server.command, server.args, server.openapi_document or ""
            )
            server.cwd = None  # likewise: no process, so no working directory
        elif server.runner == "graphql":
            server.command, server.args, server.graphql_schema = normalize_graphql(
                server.command, server.args, server.graphql_schema or ""
            )
            server.cwd = None
    except ValueError:
        session.rollback()
        raise
    if server.runner != "openapi":
        server.openapi_document = ""
    if server.runner != "graphql":
        server.graphql_schema = ""
    # Normalize OAuth (and force it off for any non-remote runner) so a stray secret can't
    # ride along on a converted server and the hash stays deterministic.
    server.oauth, server.oauth_scopes, server.oauth_client_id, server.oauth_client_secret = (
        normalize_oauth(
            server.runner,
            bool(server.oauth),
            server.oauth_scopes,
            server.oauth_client_id,
            server.oauth_client_secret,
        )
    )
    server.oauth_client_mode = normalize_oauth_client_mode(
        server.runner, server.oauth, server.oauth_client_mode
    )
    if server.runner == "docker":
        server.command, server.args, server.env, _ = _normalize_validate_docker(
            server.command, server.args, server.env, name=server.name
        )
        # Converting a local server (with a cwd) to docker: PATCH drops the form's cwd:null,
        # so clear the now-meaningless working directory here to keep the row canonical.
        server.cwd = None
        # Gate a non-docker -> docker CONVERSION on an already-ENABLED row. PATCH can't set
        # enabled=false, so the row stays enabled; without this gate it would start unreviewed
        # the moment the global docker_runner setting is toggled on (the supervisor marks it
        # failed only while the setting is off). Editing a row that was already docker stays
        # ungated (fix a broken image/env offline); enabling a disabled row is gated in
        # set_enabled; creating enabled is gated in create_server.
        if server.enabled and not was_docker:
            try:
                _require_docker_enabled(session)
            except ValueError:
                # The tracked ORM row is already mutated (reclassified/canonicalized) above AND
                # ``_require_docker_enabled`` runs a query that autoflushes it to the DB, so expiring
                # the instance would just reload the flushed runner=docker. Only a rollback undoes
                # the flushed-but-uncommitted conversion — mandatory here (unlike the shell-wrapped
                # gate above, which raises before any flush).
                session.rollback()
                raise
    # Extra `docker run` options: validated for docker (a forbidden option is a 400),
    # forced empty for every other runner so a conversion can't carry them along. The
    # tracked row is already mutated (and possibly autoflushed by the gate query above),
    # so only a rollback keeps a rejected PATCH from being persisted by a caller that
    # commits this session later.
    try:
        server.run_args = normalize_run_args(server.runner, server.run_args)
        # uvx-only, matching create: forced off on conversion away from uvx, and
        # refused where the pin has no certain placement in the launch argv.
        server.pin_mcp1 = bool(server.pin_mcp1) and server.runner == "uvx"
        if server.pin_mcp1:
            _require_pinnable_uvx(server.command, server.args)
        server.idle_timeout_s = normalize_idle_timeout(server.idle_timeout_s)
        server.start_timeout_s = normalize_startup_timeout(
            server.start_timeout_s, "start_timeout_s"
        )
        server.repo_build_timeout_s = normalize_startup_timeout(
            server.repo_build_timeout_s, "repo_build_timeout_s"
        )
        server.disabled_tools = normalize_disabled_tools(server.disabled_tools)
        server.tool_overrides = normalize_tool_overrides(
            server.tool_overrides, server.disabled_tools or []
        )
        _require_attachable_stderr(
            server.runner,
            bool(server.serialize_client_requests),
            bool(server.attach_stderr_on_error),
        )
        # Compared after normalization, so the form resending the same config doesn't
        # count as a move; a hidden `Host` sent back as "<hidden>" is the stored one.
        destination_after = _destination(server, env_before)
        incoming_env = dict(server.env or {})
        secret = changes.get("secret_env")
        if server.required_env:
            if secret is None:
                secret = set(sealed.secret_keys(env_before)) & incoming_env.keys()
            secret = set(secret) | (set(server.required_env) & incoming_env.keys())
        server.env = sealed.resolve(
            env_before,
            incoming_env,
            secret=set(secret) if secret is not None else None,
            retargeted=not editor_runs_code and destination_after != destination_before,
        )
        if server.enabled:
            _require_bindings(server)
        _require_launchable_spec(server)
    except ValueError:
        session.rollback()
        raise
    server.config_hash = compute_hash(server)  # recompute -> drives idempotent reconcile
    if changes and any(getattr(server, key) != value for key, value in before.items()):
        record_change(session, "config_saved", server)
    return repo.save_server(session, server)


@_serialized_write
def clone_server(
    session: Session,
    server_id: str,
    *,
    name: Optional[str] = None,
    owner_id: Optional[str] = None,
) -> Server:
    """Create a new server from an existing one's launch + exposure config.

    The clone gets a fresh id and a unique slug derived from its name, and is always
    created disabled (the operator reviews, then enables) so two identical servers
    never race to bind/serve. Pass ``name`` to label the copy; defaults to
    ``"<source> copy"``. Raises ``KeyError`` if the source doesn't exist.
    """
    src = repo.get_server(session, server_id)
    if src is None:
        raise KeyError(server_id)
    if src.runner == BUILTIN_RUNNER:
        raise ValueError("the built-in mcpelevator server can't be cloned")
    if src.runner == "publication":
        raise ValueError("Create another published Server by previewing and committing its blueprint.")
    new_name = (name or "").strip() or f"{src.name} copy"
    if src.required_env is not None:
        from app.plugins.detached import definition

        return create_server(
            session,
            name=new_name,
            source=src.source,
            owner_id=owner_id,
            inherited_tool_policies=src.tool_policies,
            **definition(src).launch.model_dump(),
        )
    return create_server(
        session,
        name=new_name,
        runner=src.runner,
        command=src.command,
        # Tolerate a NULL JSON column from a legacy/hand-edited row (the model
        # types these non-optional, but the DB can still hold null).
        args=list(src.args or []),
        run_args=list(src.run_args or []),
        # Decrypted and sealed again by create_server: the copy keeps the same secret
        # keys, and the values never leave the service.
        env=sealed.unseal_env(dict(src.env or {})),
        secret_env=sealed.secret_keys(dict(src.env or {})),
        cwd=src.cwd,
        setup_script=src.setup_script or "",
        # The copy gets its own checkout (keyed by its own id), built on its first start.
        repo_url=src.repo_url or "",
        repo_ref=src.repo_ref or "",
        post_clone_script=src.post_clone_script or "",
        openapi_document=src.openapi_document or "",
        graphql_schema=src.graphql_schema or "",
        pin_mcp1=bool(src.pin_mcp1),
        mcp_http=src.mcp_http,
        rest_openapi=src.rest_openapi,
        disabled_tools=list(src.disabled_tools or []),
        tool_overrides={k: dict(v) for k, v in (src.tool_overrides or {}).items()},
        inherited_tool_policies=src.tool_policies,
        normalize_schema_dialect=bool(src.normalize_schema_dialect),
        serialize_client_requests=bool(src.serialize_client_requests),
        attach_stderr_on_error=bool(src.attach_stderr_on_error),
        auth_provider=src.auth_provider,
        oauth=bool(src.oauth),
        oauth_scopes=src.oauth_scopes or "",
        oauth_client_id=src.oauth_client_id,
        oauth_client_secret=src.oauth_client_secret,
        oauth_client_mode=src.oauth_client_mode or "inherit",
        idle_timeout_s=src.idle_timeout_s,
        start_timeout_s=src.start_timeout_s,
        repo_build_timeout_s=src.repo_build_timeout_s,
        health_check_tool=src.health_check_tool,
        health_check_arguments=dict(src.health_check_arguments or {}) or None,
        health_check_command=src.health_check_command,
        health_check_interval_s=src.health_check_interval_s,
        enabled=False,
        source="clone",
        # The cloner (not the source's owner) owns the copy — cloning is a create.
        owner_id=owner_id,
    )


def missing_bindings(server: Server) -> list[str]:
    if not server.required_env:
        return []
    env = server.env or {}
    missing = []
    for key in sorted(set(server.required_env)):
        value = env.get(key, "")
        if sealed.is_sealed(value):
            value = sealed.unseal(value)
        if not value or not value.strip():
            missing.append(key)
    return missing


def _require_bindings(server: Server) -> None:
    missing = missing_bindings(server)
    if missing:
        raise ValueError("Missing bindings: " + ", ".join(missing))


def require_startable(session: Session, server: Server) -> None:
    if server.runner not in (*RUNNERS, BUILTIN_RUNNER, "publication"):
        raise ValueError(f"unknown runner {server.runner!r}")
    # Enabling a docker server is the point the root-equivalent gate bites (import/create
    # left it disabled and reviewable).
    if server.runner == "docker":
        _require_docker_enabled(session)
    elif local_exec_invokes_docker(server.runner, server.command, server.args) or scripts_invoke_docker(
        server.runner, server.setup_script, server.post_clone_script, server.health_check_command
    ):
        raise ValueError("Docker CLI invocations require the docker runner")
    _require_bindings(server)


@_serialized_write
def set_enabled(session: Session, server_id: str, enabled: bool) -> Server:
    server = repo.get_server(session, server_id)
    if server is None:
        raise KeyError(server_id)
    if enabled:
        require_startable(session, server)
    server.enabled = enabled
    return repo.save_server(session, server)


@_serialized_write
def delete_server(session: Session, server_id: str) -> bool:
    """Thin serialized wrapper over ``repo.delete_server``: a delete racing a threaded
    update that already loaded the row would otherwise make the update's commit blow up
    with a StaleDataError (UPDATE matching 0 rows) instead of ordering deterministically."""
    return repo.delete_server(session, server_id)


# Node/Python launchers we recognize so the runner badge is meaningful. Anything
# else is stored as a generic `command` (still launched verbatim).
_NPX_LAUNCHERS = {"npx", "npx.cmd", "bunx", "pnpm", "node"}
# .exe basenames included so a Claude-Desktop-on-Windows config imports as the
# uvx runner (and gets the pin_mcp1 toggle) — _launcher_basename normalizes the
# path but keeps the suffix, mirroring npx.cmd in _NPX_LAUNCHERS.
_UVX_LAUNCHERS = {"uvx", "uv", "uvx.exe", "uv.exe"}


def _infer_runner(command: str) -> str:
    # Match on the basename so an absolute launcher path (e.g. "/usr/local/bin/docker",
    # as Claude Desktop configs commonly write) infers the right runner, not "command".
    base = _launcher_basename(command)
    if base in _NPX_LAUNCHERS:
        return "npx"
    if base in _UVX_LAUNCHERS:
        return "uvx"
    if _is_docker_launcher(command):
        return "docker"
    return "command"


@_serialized_write
def import_mcp_servers(
    session: Session,
    data: dict,
    *,
    owner_id: Optional[str] = None,
    allow_local: bool = True,
) -> tuple[list[Server], list[dict], list[dict]]:
    """Create servers from the standard Claude-Desktop ``mcpServers`` JSON shape.

    Accepts either ``{"mcpServers": {...}}`` or a bare ``{name: {...}}`` map.
    Stdio entries (``command`` + ``args`` + ``env``) become local servers; remote
    entries (``url`` / ``type: sse|streamable-http|http``) become ``remote`` servers
    that proxy the upstream URL. All are stored verbatim and disabled (the user
    reviews, then enables).

    Returns ``(created, skipped, warnings)``. ``warnings`` is a list of
    ``{"name", "warnings": [...]}`` — non-fatal notes for a created (disabled) server the
    operator should see BEFORE enabling, chiefly a docker ``run`` option the hardened runner
    dropped (mount, ``--network none``, ``--env-file``, …). These are also logged, but the
    import response surfaces them so the reviewer isn't blind to the transformation.
    """
    servers_map = data.get("mcpServers") if isinstance(data, dict) and "mcpServers" in data else data
    if not isinstance(servers_map, dict):
        raise ValueError("expected an object with an 'mcpServers' map of servers")

    created: list[Server] = []
    skipped: list[dict] = []
    warnings: list[dict] = []
    for name, entry in servers_map.items():
        if not isinstance(entry, dict):
            skipped.append({"name": str(name), "reason": "entry is not an object"})
            continue
        # Accept the URL under "url" or Gemini CLI's "httpUrl" (its Streamable-HTTP shape,
        # which our own install snippets emit — see frontend/src/lib/install.ts).
        url = entry.get("url") or entry.get("httpUrl")
        # mcpServers configs spell the remote transport as either "type" or "transport";
        # a bare httpUrl implies streamable-http.
        etype = entry.get("type") or entry.get("transport")
        if etype is None and entry.get("httpUrl") and not entry.get("url"):
            etype = "streamable-http"
        if url or etype in ("sse", "streamable-http", "http"):
            # A remote (already-HTTP) MCP server: elevate it as a proxied remote runner.
            if not url:
                skipped.append({"name": str(name), "reason": "remote entry has no url"})
                continue
            try:
                created.append(
                    create_server(
                        session,
                        name=str(name),
                        runner="remote",
                        command=str(url),
                        args=[str(etype)] if etype else [],
                        # mcpServers remote entries carry auth as `headers`; fall back to
                        # `env` for tools that (incorrectly) reuse it for header values.
                        env=dict(entry.get("headers") or entry.get("env") or {}),
                        source="import",
                        enabled=False,
                        owner_id=owner_id,
                    )
                )
            # A malformed entry (e.g. non-mapping `headers`/`env` → dict() raises
            # TypeError, or a bad URL/transport → ValueError) is skipped, never fatal.
            except (ValueError, TypeError) as exc:
                skipped.append({"name": str(name), "reason": str(exc)})
            continue
        command = entry.get("command")
        if not command:
            skipped.append({"name": str(name), "reason": "no command to launch"})
            continue
        # Per-entry (not whole-import) runner policy: a member without local-runner
        # permission still imports the remote entries above; local ones surface here
        # as reviewable skips instead of failing the batch.
        if not allow_local:
            skipped.append(
                {
                    "name": str(name),
                    "reason": "your account may not create local-runner servers",
                }
            )
            continue
        sink: list[str] = []
        try:
            created.append(
                create_server(
                    session,
                    name=str(name),
                    runner=_infer_runner(command),
                    command=str(command),
                    args=list(entry.get("args") or []),
                    env=dict(entry.get("env") or {}),
                    source="import",
                    enabled=False,
                    owner_id=owner_id,
                    warnings_sink=sink,
                )
            )
            if sink:  # a docker paste whose dropped run-options the operator must know about
                warnings.append({"name": str(name), "warnings": sink})
        except (ValueError, TypeError) as exc:
            skipped.append({"name": str(name), "reason": str(exc)})
    return created, skipped, warnings
