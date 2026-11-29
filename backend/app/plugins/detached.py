"""A blueprint launch plan that runs on an existing Server runner."""

from typing import Annotated, Literal

from app.api.schemas import AuthProvider, OauthClientMode, ToolOverride
from app.auth import policy
from app.auth.principal import Principal
from app.db.models import RUNNERS, Server
from app.plugins.blueprints import WireModel
from app.registry import service
from fastapi import HTTPException
from pydantic import Field, field_validator
from sqlmodel import Session

BindingName = Annotated[str, Field(pattern=r"^[!#$%&'*+.^_`|~0-9A-Za-z-]+$")]


class Launch(WireModel):
    runner: str
    command: str
    args: list[str] = Field(default_factory=list)
    run_args: list[str] = Field(default_factory=list)
    cwd: str | None = None
    setup_script: str = ""
    repo_url: str = ""
    repo_ref: str = ""
    post_clone_script: str = ""
    openapi_document: str = ""
    graphql_schema: str = ""
    pin_mcp1: bool = False
    mcp_http: bool = True
    rest_openapi: bool = False
    auth_provider: AuthProvider = "inherit"
    disabled_tools: list[str] = Field(default_factory=list)
    tool_overrides: dict[str, ToolOverride] = Field(default_factory=dict)
    normalize_schema_dialect: bool = False
    serialize_client_requests: bool = False
    attach_stderr_on_error: bool = False
    oauth: bool = False
    oauth_scopes: str = ""
    oauth_client_mode: OauthClientMode = "inherit"
    idle_timeout_s: int | None = None
    start_timeout_s: int | None = None
    repo_build_timeout_s: int | None = None
    health_check_tool: str | None = None
    health_check_arguments: dict | None = None
    health_check_command: str | None = None
    health_check_interval_s: int | None = None
    required_env: list[BindingName] = Field(default_factory=list)

    @field_validator("runner")
    @classmethod
    def existing_runner(cls, value: str) -> str:
        if value not in RUNNERS:
            raise ValueError("Expected an existing runner")
        return value


class Definition(WireModel):
    version: Literal[1]
    name: str = Field(min_length=1)
    launch: Launch


def definition(server: Server) -> Definition:
    values = {
        key: getattr(server, key)
        for key in Launch.model_fields
        if key not in {"required_env", "args", "run_args"}
    }
    return Definition(
        version=1,
        name=server.name,
        launch=Launch(
            **values,
            args=server.args or [],
            run_args=server.run_args or [],
            required_env=sorted(
                set(server.required_env or []) | (server.env or {}).keys()
            ),
        ),
    )


def prepare(
    session: Session, principal: Principal, launch: Launch, *, name: str, source: str
) -> Server:
    runner = service.effective_runner(launch.runner, launch.command)
    policy.require_runner_allowed(principal, runner)
    try:
        server = service.prepare_server(
            session,
            name=name,
            source=source,
            owner_id=principal.user_id,
            **launch.model_dump(),
        )
    except ValueError:
        raise HTTPException(422, "Invalid detached launch configuration") from None
    if server.env:
        raise HTTPException(
            422, "Declare bindings in required_env instead of embedding values"
        )
    return server
