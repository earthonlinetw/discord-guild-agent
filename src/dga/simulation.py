"""Explicit, network-free test and replay transports. Never a provider fallback."""

from __future__ import annotations

import asyncio
from collections import deque

from .config import Model
from .context import Request
from .domain import Blocked, Data, Role, Scope, pack
from .effects import Action, Observation
from .providers import Reply


class Clock:
    def __init__(self) -> None:
        self.now = 1800000000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class Scripted:
    external = False

    def __init__(self, *answers: Reply | BaseException | Data):
        self.answers = deque(answers)
        self.inputs: list[tuple[Role, Request]] = []
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.release.set()

    async def complete(self, role: Role, model: Model, request: Request) -> Reply:
        self.inputs.append((role, request))
        self.started.set()
        await self.release.wait()
        if not self.answers:
            raise Blocked("fixture_exhausted")
        answer = self.answers.popleft()
        if isinstance(answer, BaseException):
            raise answer
        return (
            answer if isinstance(answer, Reply) else Reply(pack(answer), reported_model=model.name)
        )


class SimDiscord:
    live = False

    def __init__(self) -> None:
        self.sent: list[tuple[Scope, Action, str]] = []
        self.remote: dict[str, str] = {}
        self.denied: set[str] = set()
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.release.set()
        self.failures: deque[Exception] = deque()
        self.timeout_after = False
        self.ambiguous = False
        self.memberships: dict[tuple[str, str, str], str] = {}
        self.permissions: dict[str, int] = {}
        self.hierarchy = True
        self.safe_overwrites = True

    def membership(self, scope: Scope, action: Action) -> tuple[str, str, str]:
        return scope.guild, action.params["member_id"], action.params["role_id"]

    async def access(self, scope: Scope, owner: str) -> bool:
        return scope.key not in self.denied

    async def inspect(self, scope: Scope, action: Action, op: str, receipt: str) -> Observation:
        if action.kind == "case_role":
            key = self.membership(scope, action)
            present = key in self.memberships
            return Observation(
                present == action.params["present"],
                (self.memberships.get(key) == op if present else op in self.remote)
                and not self.ambiguous,
                {
                    "role_id": key[2],
                    "member_id": key[1],
                    "permissions": self.permissions.get(key[2], 0),
                    "can_manage": True,
                    "assignable": self.hierarchy,
                    "safe_overwrites": self.safe_overwrites,
                    "protected": False,
                    "present": present,
                },
            )
        if action.kind not in {"reply_message", "send_message"}:
            raise Blocked("unsupported_operation")
        remote = self.remote.get(op)
        if remote and not self.ambiguous:
            return Observation(True, True, {"id": remote})
        return Observation()

    async def dispatch(self, scope: Scope, action: Action, op: str) -> str:
        self.started.set()
        self.sent.append((scope, action, op))
        await self.release.wait()
        if self.failures:
            raise self.failures.popleft()
        receipt = str(1000 + len(self.sent))
        self.remote[op] = receipt
        if action.kind == "case_role":
            key = self.membership(scope, action)
            if action.params["present"]:
                self.memberships[key] = op
            else:
                self.memberships.pop(key, None)
        if self.timeout_after:
            raise TimeoutError
        return receipt
