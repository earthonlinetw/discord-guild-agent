"""Value types crossing the gateway, model and effect boundaries."""

from __future__ import annotations

import json
import re
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

type Data = dict[str, Any]
type Clock = Callable[[], float]
type Role = Literal["main", "decision", "council", "compaction", "vision"]
type Audience = Literal["public", "private", "case"]
type Priority = Literal["low", "normal", "high"]
PRIORITIES = {"low": 0, "normal": 5, "high": 10}
Snowflake = Annotated[str, Field(pattern=r"^[1-9][0-9]{0,19}$")]
Name = Annotated[str, Field(pattern=r"^[a-zA-Z][a-zA-Z0-9_-]{0,47}$")]
Ref = Annotated[str, Field(pattern=r"^[a-zA-Z0-9_-]{1,64}$")]
Reason = Annotated[str, Field(min_length=1, max_length=480)]


def uid() -> str:
    return uuid.uuid4().hex


def pack(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def unique_object(pairs: list[tuple[str, Any]]) -> Data:
    obj = dict(pairs)
    if len(pairs) != len(obj):
        raise ValueError("duplicate fields")
    return obj


def unpack(value: str) -> Any:
    def invalid(_: str) -> None:
        raise ValueError("invalid number")

    return json.loads(value, object_pairs_hook=unique_object, parse_constant=invalid)


def instant(value: str) -> float:
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        raise ValueError("missing offset")
    return dt.timestamp()


def iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, UTC).isoformat()


class Contract(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, strict=True, allow_inf_nan=False, hide_input_in_errors=True
    )


class Scope(Contract):
    guild: Snowflake
    channel: Snowflake
    agent: Name
    case: Ref | None = None

    @property
    def key(self) -> str:
        return f"{self.guild}:{self.channel}:{self.agent}:{self.case or '-'}"

    @classmethod
    def parse(cls, key: str) -> Scope:
        guild, channel, agent, case = key.split(":")
        return cls(guild=guild, channel=channel, agent=agent, case=None if case == "-" else case)


class Event(Contract):
    scope: Scope
    kind: Annotated[str, Field(pattern=r"^[a-z][a-z_.]{1,64}$")]
    source_key: Annotated[str, Field(min_length=1, max_length=200)]
    actor: Snowflake | None = None
    at: float = Field(default_factory=time.time)
    text: str = Field(default="", max_length=6000)
    message_id: Snowflake | None = None
    source: Literal["gateway", "interaction", "scheduler", "runtime", "operator"] = "gateway"
    direct: bool = False
    responder: Name | None = None
    own: bool = False
    cause: Ref | None = None
    correlation: Ref = Field(default_factory=uid)
    revision: str = Field(default="", max_length=128)
    attachments: list[Snowflake] = Field(default_factory=list, max_length=10)


@dataclass(frozen=True, slots=True)
class Work:
    id: str
    scope: Scope
    kind: str
    owner: str
    goal: str
    refs: tuple[str, ...]
    run: str
    generation: int
    control: tuple[int, ...]
    payload: Data
    attempt: int
    checkpoint: Data


@dataclass(frozen=True, slots=True)
class Outcome:
    state: Literal["completed", "blocked", "failed", "retry_scheduled", "waiting", "cancelled"]
    code: str
    retry_after: float = 0


@dataclass(frozen=True, slots=True)
class Result:
    status: Literal[
        "success", "partial", "failed", "unknown", "blocked", "unavailable", "already_satisfied"
    ]
    summary: str
    data: Data = field(default_factory=dict)
    effect_id: str | None = None
    retry_after: float = 0
    verified: bool = False

    @property
    def ok(self) -> bool:
        return self.status in {"success", "already_satisfied"}

    def view(self) -> Data:
        return {
            "status": self.status,
            "summary": self.summary,
            "data": self.data,
            "effect_id": self.effect_id,
            "verified": self.verified,
            "retryable": self.retry_after > 0,
        }


class Blocked(Exception):  # noqa: N818
    """Only fixed, non-sensitive reason codes may leave an adapter."""

    def __init__(self, code: str, retry_after: float = 0) -> None:
        self.code = code if re.fullmatch("[a-z0-9_]{1,64}", code) else "unavailable"
        self.retry_after = retry_after
        super().__init__(self.code)


class Interrupted(Blocked):
    """A control or lease fence closed while work was in progress."""


_SENSITIVE = re.compile(
    r"https?://\S*/webhooks/\S+|https?://\S+\?[^\s]*(?:sig|token|ex|hm|key)=[^\s]+"
    r"|(?:bearer|bot)\s+[A-Za-z0-9_.-]{20,}"
    r"|(?:api[_-]?key|password|authorization|secret|access_token)\s*[:=]\s*\S+"
    r"|(?:sk-[a-zA-Z0-9_-]{16,}|[A-Za-z0-9_-]{23,}\.[A-Za-z0-9_-]{6,}\.[A-Za-z0-9_-]{20,})",
    re.I,
)


def minimize(text: str, limit: int = 2000) -> str:
    """Defense in depth for evidence, not a permission to export it."""
    return _SENSITIVE.sub("[redacted]", text.replace("\x00", ""))[:limit]
