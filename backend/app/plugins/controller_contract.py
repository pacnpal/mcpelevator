"""Version 1 of the declarative controller contribution and its worker result."""

from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, model_validator

Short = Annotated[str, Field(min_length=1, max_length=240)]
Key = Annotated[str, Field(pattern=r"^[a-zA-Z][a-zA-Z0-9_]{0,63}$")]
Host = Annotated[
    str,
    Field(
        max_length=253,
        pattern=r"^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{0,62}$",
    ),
]


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class FormField(Model):
    key: Key
    label: Short
    kind: Literal["text", "secret", "lines"]
    stage: Literal["connection", "policy"] = "connection"
    hint: str = Field(default="", max_length=400)
    dependsOn: Key | None = None


Scope = Annotated[str, Field(pattern=r"^[\x21\x23-\x5b\x5d-\x7e]{1,96}$")]


class OAuthBinding(Model):
    version: Literal[1]
    label: Short
    binding: Key
    issuer: Short
    authorize: Short
    token: Short
    scopes: list[Scope] = Field(min_length=1, max_length=48)
    optionalScopes: list[Scope] = Field(default_factory=list, max_length=48)

    @model_validator(mode="after")
    def fixed_endpoints(self):
        for value in (self.authorize, self.token):
            url = urlsplit(value)
            if (url.scheme != "https" or not url.hostname or url.username is not None
                    or url.password is not None or url.query or url.fragment
                    or not url.path.startswith("/") or any(c.isspace() or c == chr(92) for c in value)):
                raise ValueError("Expected a fixed HTTPS OAuth endpoint")
        issuer = urlsplit(self.issuer)
        if issuer.scheme != "https" or not issuer.hostname or issuer.query or issuer.fragment or issuer.username is not None:
            raise ValueError("Expected a fixed HTTPS issuer")
        if set(self.scopes) & set(self.optionalScopes):
            raise ValueError("Overlapping OAuth scopes")
        return self


class Controller(Model):
    point: Literal["exposure.controller@1"]
    id: Annotated[str, Field(pattern=r"^[a-z][a-z0-9-]{0,79}$")]
    title: Short
    fields: list[FormField] = Field(max_length=32)
    modes: dict[Key, Short] = Field(min_length=1, max_length=12)
    hostnameOptionsFrom: Key | None = None
    oauth: OAuthBinding | None = None
    continuationVersion: Literal[1] | None = None
    interval: int = Field(default=60, ge=15, le=3600)

    @model_validator(mode="after")
    def unique_fields(self):
        if len(self.fields) != len({f.key for f in self.fields}):
            raise ValueError("Duplicate form field")
        parents = {f.key: f.dependsOn for f in self.fields if f.kind == "text"}
        if self.hostnameOptionsFrom is not None and (
            self.hostnameOptionsFrom not in parents or "publicHostname" in {f.key for f in self.fields}
        ):
            raise ValueError("Hostname discovery requires a text field and reserves the publicHostname choice key")
        for field in self.fields:
            parent = field.dependsOn
            seen = {field.key}
            while parent is not None:
                if field.kind != "text" or parent not in parents or parent in seen:
                    raise ValueError("Choice dependencies must reference acyclic text fields")
                seen.add(parent)
                parent = parents[parent]
        if self.oauth and self.oauth.binding not in {f.key for f in self.fields if f.kind == "secret"}:
            raise ValueError("OAuth requires a declared secret binding")
        return self


GRANTS = {"registry.read", "external.reconcile", "endpoints.declare"}


class Assertion(Model):
    header: Annotated[str, Field(pattern=r"^[a-z][a-z0-9-]{1,70}$")]
    issuer: Short
    jwks: Short
    audience: Short
    # At least one signed string claim must exactly match an allowed value.
    userClaim: Key | None = None
    requiredClaims: dict[Key, Short] = Field(default_factory=dict, max_length=8)
    identities: dict[Key, list[Short]] = Field(min_length=1, max_length=8)

    @model_validator(mode="after")
    def trusted_key_location(self):
        issuer, keys = urlsplit(self.issuer), urlsplit(self.jwks)
        if (
            issuer.scheme != "https"
            or keys.scheme != "https"
            or not issuer.hostname
            or issuer.netloc != keys.netloc
            or issuer.username
            or issuer.password
            or issuer.fragment
            or issuer.query
            or keys.fragment
            or keys.query
        ):
            raise ValueError("Expected HTTPS issuer and same-origin key set")
        return self


class Endpoint(Model):
    target: Short
    path: Annotated[
        str,
        Field(
            pattern=r"^/(?:[a-z][a-z0-9-]*/)?[sg]/[a-zA-Z0-9_-]+/mcp$", max_length=320
        ),
    ]
    auth: Literal["bearer", "assertion"]
    assertion: Assertion | None = None

    @model_validator(mode="after")
    def auth_profile(self):
        if (self.auth == "assertion") != (self.assertion is not None):
            raise ValueError("Invalid authentication profile")
        return self


class Outcome(Model):
    status: Literal["ready", "progress", "review", "blocked", "retry", "discovered"]
    continuation: str = Field(default="", pattern=r"^(?:[a-f0-9]{64})?$", repr=False)
    message: str = Field(max_length=1024)
    review: str = Field(default="", pattern=r"^(?:[a-f0-9]{64})?$")
    state: dict = Field(default_factory=dict)
    endpoints: list[Endpoint] = Field(default_factory=list, max_length=512)
    preview: list[Annotated[str, Field(max_length=600)]] = Field(default_factory=list, max_length=512)
    recipes: dict[Short, dict] = Field(default_factory=dict, max_length=1024)
    choices: dict[Key, dict[str, Short]] = Field(default_factory=dict)
    outputs: dict[Key, str] = Field(default_factory=dict, max_length=4)
