"""Separate v2 configuration: references only, never serialize runtime credentials."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Annotated, Literal, Self
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import yaml
from pydantic import Field, model_validator

from .domain import Audience, Blocked, Contract, Name, Reason, Role, Scope, Snowflake

EnvName = Annotated[str, Field(pattern=r"^[A-Z_][A-Z0-9_]{1,95}$")]


class Model(Contract):
    name: str = Field(min_length=1, max_length=128)
    endpoint: str = ""
    api_key_env: EnvName | None = None
    data: list[Audience] = Field(default_factory=list)
    window: int = Field(default=32768, ge=1024, le=4000000)
    output: int = Field(default=2048, ge=64)
    concurrency: int = Field(default=2, ge=1, le=32)
    timeout: float = Field(default=45, gt=0, le=300)
    json_mode: bool = False
    output_parameter: Literal["max_tokens", "max_completion_tokens"] = "max_tokens"
    retries: int = Field(default=2, ge=0, le=5)
    image_reserve: int = Field(default=4096, ge=1024, le=100000)
    accepted_aliases: list[str] = Field(default_factory=list, max_length=12)
    require_reported_model: bool = False

    @model_validator(mode="after")
    def limits(self) -> Self:
        if self.output >= self.window:
            raise ValueError("invalid completion reserve")
        if self.endpoint:
            validate_endpoint(self.endpoint)
        return self


def validate_endpoint(endpoint: str) -> None:
    url = urlsplit(endpoint)
    local = url.hostname in {"127.0.0.1", "::1", "localhost"}
    if (
        not url.hostname
        or url.username is not None
        or url.password is not None
        or url.query
        or url.fragment
        or (url.scheme != "https" and not (local and url.scheme == "http"))
    ):
        raise ValueError("invalid provider origin")


class Persona(Contract):
    prompt: str = Field(default="Helpful guild governor.", max_length=3000)
    bot_token_env: EnvName | None = None
    bot_id: Snowflake | None = None
    main: Model | None = None
    council: Model | None = None


class Channel(Contract):
    label: str = Field(default="", max_length=64)
    audience: Literal["public", "private"] = "private"
    content: bool = False
    attachments: bool = False
    emoji_sources: list[Snowflake] = Field(default_factory=list, max_length=32)
    publish: bool = False
    research: bool = False
    operations: bool = False
    events: list[str] = Field(default_factory=lambda: ["message.created"])

    @model_validator(mode="after")
    def supported(self) -> Self:
        kinds = {
            "message.created",
            "message.edited",
            "message.deleted",
            "channel.created",
            "channel.updated",
            "channel.deleted",
            "thread.created",
            "thread.updated",
            "thread.deleted",
            "role.created",
            "role.updated",
            "role.deleted",
            "guild.updated",
            "member.joined",
            "member.left",
            "member.updated",
            "audit.created",
        }
        if not set(self.events) <= kinds:
            raise ValueError("unsupported gateway subscription")
        if any(not k.startswith("message.") for k in self.events) and (
            not self.operations or self.audience != "private"
        ):
            raise ValueError("guild events require a private operations channel")
        if self.research and self.audience != "public":
            raise ValueError("research requires an explicitly public channel")
        return self


class Grant(Contract):
    role_id: Snowflake
    eligibility: Reason
    permission_ceiling: int = Field(ge=0)
    review_seconds: int = Field(default=604800, ge=60, le=31536000)
    allow_administrator: bool = False


class Objective(Contract):
    key: Name
    channel_id: Snowflake
    purpose: Reason
    every_seconds: int = Field(ge=60, le=31536000)
    expires_at: str
    occurrences: int = Field(ge=1, le=365)
    event: str | None = None


class Guild(Contract):
    label: str = Field(default="", max_length=64)
    primary: Name
    agents: list[Name] = Field(min_length=1, max_length=16)
    channels: dict[Snowflake, Channel] = Field(min_length=1)
    operators: list[Snowflake] = Field(min_length=1)
    recovery_channel: Snowflake | None = None
    protected_roles: list[Snowflake] = Field(default_factory=list)
    cosmetic_roles: list[Snowflake] = Field(default_factory=list)
    managed_channels: list[Snowflake] = Field(default_factory=list)
    destructive: list[Name] = Field(default_factory=list)
    roles: dict[Name, Grant] = Field(default_factory=dict)
    tools: list[Name] = Field(default_factory=list)
    mandate: str = Field(
        default="Govern this community within explicit delegated authority.", max_length=3000
    )
    council: list[Name] = Field(default_factory=list)
    required_voters: list[Name] = Field(default_factory=list)
    objectives: list[Objective] = Field(default_factory=list, max_length=20)
    quorum: int = Field(default=1, ge=1)
    mode: Literal["autonomous", "plan_only", "observe_only"] = "autonomous"
    policy_version: int = Field(default=1, ge=1)

    @model_validator(mode="after")
    def consistency(self) -> Self:
        from .domain import instant

        if not set(self.required_voters) <= set(self.council):
            raise ValueError("unknown required voter")
        if len({o.key for o in self.objectives}) != len(self.objectives):
            raise ValueError("duplicate objective")
        for obj in self.objectives:
            instant(obj.expires_at)
            if obj.channel_id not in self.channels or (
                obj.event and obj.event not in self.channels[obj.channel_id].events
            ):
                raise ValueError("objective outside scope")
        if self.primary not in self.agents or not set(self.council) <= set(self.agents):
            raise ValueError("agent not delegated")
        if len(set(self.council)) != len(self.council) or (
            self.council and self.quorum > len(self.council)
        ):
            raise ValueError("invalid electorate")
        if self.recovery_channel in self.channels or self.recovery_channel in self.managed_channels:
            raise ValueError("recovery channel must be outside data scopes")
        ids = [g.role_id for g in self.roles.values()]
        if len(set(ids)) != len(ids) or set(ids).intersection(self.protected_roles):
            raise ValueError("conflicting role options")
        if set(self.cosmetic_roles).intersection([*ids, *self.protected_roles]):
            raise ValueError("conflicting cosmetic roles")
        if not set(self.destructive) <= set(self.tools):
            raise ValueError("destructive capabilities must also be explicitly enabled")
        return self


class Limits(Contract):
    workers: int = Field(default=3, ge=1, le=32)
    lease: float = Field(default=240, ge=1, le=900)
    rounds: int = Field(default=12, ge=1, le=50)
    seconds: float = Field(default=180, gt=0, le=600)
    tokens: int = Field(default=100000, ge=256)
    requests: int = Field(default=40, ge=1, le=200)
    wire_requests: int = Field(default=160, ge=1, le=500)
    mutations: int = Field(default=8, ge=1, le=50)
    runs: int = Field(default=5, ge=1, le=20)
    children: int = Field(default=8, ge=1, le=50)
    coalesce: float = Field(default=2, ge=0, le=10)
    direct_window: float = Field(default=0.25, ge=0, le=1)
    max_age: float = Field(default=5, gt=0, le=30)
    batch: int = Field(default=50, ge=1, le=100)
    cooldown: float = Field(default=10, ge=0, le=3600)
    backlog: int = Field(default=500, ge=1, le=10000)
    event_ttl: int = Field(default=900, ge=10)
    deferrals: int = Field(default=2, ge=0, le=5)
    soft_ratio: float = Field(default=0.75, ge=0.3, le=1)
    retention_days: int = Field(default=30, ge=1, le=365)
    schedule_quota: int = Field(default=50, ge=1, le=500)


class Files(Contract):
    enabled: bool = False
    root: str = "data/v2-artifacts"
    max_bytes: int = Field(default=1_000_000, ge=1, le=10_485_760)
    scope_bytes: int = Field(default=10_000_000, ge=1, le=104_857_600)
    allow_shared: bool = False


class Web(Contract):
    enabled: bool = False
    search_url: str = ""
    max_bytes: int = Field(default=1_000_000, ge=1, le=3_000_000)
    max_results: int = Field(default=8, ge=1, le=20)
    ttl: int = Field(default=3600, ge=1, le=86400)
    max_calls: int = Field(default=6, ge=1, le=25)
    domains: list[str] = Field(default_factory=list, max_length=32)
    topics: list[Reason] = Field(default_factory=list, max_length=48)

    @model_validator(mode="after")
    def check(self) -> Self:
        if self.search_url:
            validate_endpoint(self.search_url)
        return self


class Dashboard(Contract):
    enabled: bool = False
    port: int = Field(default=8790, ge=1024, le=65535)
    token_env: EnvName = "DGA_DASHBOARD_TOKEN"


class Settings(Contract):
    deployment: Literal["simulation", "shadow", "live"] = "simulation"
    database: str = "data/v2.db"
    timezone: str = "UTC"
    armed_guilds: list[Snowflake] = Field(default_factory=list)
    local_shadow_inference: bool = False
    agents: dict[Name, Persona] = Field(min_length=1)
    guilds: dict[Snowflake, Guild] = Field(min_length=1)
    models: dict[Role, Model]
    limits: Limits = Field(default_factory=Limits)
    files: Files = Field(default_factory=Files)
    web: Web = Field(default_factory=Web)
    dashboard: Dashboard = Field(default_factory=Dashboard)

    @model_validator(mode="after")
    def validate_deployment(self) -> Self:
        if self.timezone != "UTC":
            ZoneInfo(self.timezone)
        if "://" in self.database or self.database.startswith("file:"):
            raise ValueError("expected a dedicated SQLite file")
        if not {"main", "decision"} <= self.models.keys():
            raise ValueError("decision and main must be explicit")
        if any(not set(g.agents) <= self.agents.keys() for g in self.guilds.values()):
            raise ValueError("unconfigured agent")
        if any(g.council for g in self.guilds.values()) and "council" not in self.models:
            raise ValueError("configure a council model")
        if self.armed_guilds and self.deployment != "live":
            raise ValueError("only live instances may be armed")
        if not set(self.armed_guilds) <= self.guilds.keys():
            raise ValueError("unknown guild")
        if self.local_shadow_inference:
            enabled = [
                *self.models.values(),
                *(m for a in self.agents.values() for m in (a.main, a.council) if m),
            ]
            if self.deployment != "shadow" or any(
                urlsplit(m.endpoint).hostname not in {"127.0.0.1", "::1"} or not m.data
                for m in enabled
            ):
                raise ValueError("shadow providers must be approved numeric loopback endpoints")
            if self.web.enabled:
                raise ValueError("no web egress in shadow")
        if self.deployment == "live":
            bot_ids = [p.bot_id for p in self.agents.values() if p.bot_id]
            if len(set(bot_ids)) != len(bot_ids) or len(set(self.armed_guilds)) != len(
                self.armed_guilds
            ):
                raise ValueError("duplicate bot or guild identity")
            if self.database == ":memory:" or not self.armed_guilds:
                raise ValueError("live requires durable state and explicit cutover")
            for guild in self.guilds.values():
                if not guild.recovery_channel:
                    raise ValueError("missing recovery channel")
                for agent in guild.agents:
                    persona = self.agents[agent]
                    if agent != guild.primary and not (persona.bot_token_env or persona.bot_id):
                        continue  # A purely advisory persona has no Discord client.
                    if not persona.bot_token_env or not persona.bot_id:
                        raise ValueError("missing bot identity")
            enabled_models = [
                *self.models.values(),
                *(m for a in self.agents.values() for m in (a.main, a.council) if m),
            ]
            for model in enabled_models:
                if not model.endpoint or not model.data:
                    raise ValueError("missing endpoint")
        if self.limits.seconds >= self.limits.lease:
            raise ValueError("lease must exceed run deadline")
        return self

    def guild(self, scope: Scope) -> Guild:
        guild = self.guilds.get(scope.guild)
        if not guild or scope.agent not in guild.agents or scope.channel not in guild.channels:
            raise Blocked("scope_denied")
        return guild

    def channel(self, scope: Scope) -> Channel:
        return self.guild(scope).channels[scope.channel]

    def audience(self, scope: Scope) -> Audience:
        channel = self.channel(scope)
        return "case" if scope.case else channel.audience

    def model(self, role: Role, agent: str) -> Model:
        override = getattr(self.agents[agent], role, None)
        model = override or self.models.get(role)
        if not isinstance(model, Model):
            raise Blocked("model_unconfigured")
        return model


def credential(name: str) -> str:
    value = os.environ.get(name, "")
    if not value or not value.strip() or "${" in value:
        raise Blocked("missing_credential")
    return value


def load(path: Path) -> Settings:
    """Only read operator-selected v2 YAML. Never interpolate credentials."""
    if path.suffix not in {".yaml", ".yml"}:
        raise Blocked("expected_yaml")
    try:
        text = path.read_text(encoding="utf-8-sig")
        if re.search(r"\$\{", text):
            raise ValueError("unresolved placeholder")
        return Settings.model_validate(yaml.safe_load(text))
    except Exception:
        # Parser and validation errors can include sensitive input.
        raise Blocked("invalid_configuration") from None
