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
        self.channels: dict[tuple[str, str], Data] = {}
        self.reject_nsfw = False
        self.refused_members: set[str] = set()
        self.attachments: dict[tuple[str, str, str], tuple[str, str, bytes]] = {}

    async def attachment(
        self, scope: Scope, message: str, attachment: str, limit: int
    ) -> tuple[str, str, bytes]:
        found = self.attachments.get((scope.key, message, attachment))
        if not found:
            raise Blocked("not_found")
        return found

    async def query(self, scope: Scope, kind: str, params: Data) -> Data:
        from .tools.channels import snapshot

        if kind in {"inventory", "list_categories"}:
            return {
                "items": [
                    snapshot(row)
                    for (guild, _), row in self.channels.items()
                    if guild == scope.guild
                ]
            }
        if kind in {"layout_read", "get_channel_info"}:
            raw = self.channels.get((scope.guild, params.get("channel_id", scope.channel)))
            if not raw:
                raise Blocked("not_found")
            return snapshot(raw)
        if kind == "get_server_info":
            return {"id": scope.guild, "name": "Simulation"}
        raise Blocked("unsupported_simulation_read")

    def membership(self, scope: Scope, action: Action) -> tuple[str, str, str]:
        return scope.guild, action.params["member_id"], action.params["role_id"]

    async def access(self, scope: Scope, owner: str) -> bool:
        return scope.key not in self.denied

    async def inspect(self, scope: Scope, action: Action, op: str, receipt: str) -> Observation:
        from .adapters.channels import CHANNELS, desired
        from .tools.channels import fingerprint, snapshot

        if action.kind in CHANNELS:
            existing, want = desired(action)
            rid = existing or (self.remote.get(op) if not self.ambiguous else None)
            raw = self.channels.get((scope.guild, rid)) if rid else None
            if self.reject_nsfw and "nsfw" in want:
                raise Blocked("nsfw_unverifiable")
            if not raw:
                if existing:
                    raise Blocked("not_found")
                return Observation()
            view = snapshot(raw)
            ok = all(view.get(k) == v for k, v in want.items())
            if (
                not ok
                and action.params.get("expected")
                and fingerprint(view) != action.params["expected"]
            ):
                raise Blocked("external_change")
            return Observation(ok, op in self.remote, view)
        if action.kind in {"add_roles_bulk", "assign_role", "remove_role"}:
            if action.params["member_id"] in self.refused_members:
                raise Blocked("role_hierarchy_or_scope")
            present = self.membership(scope, action) in self.memberships
            return Observation(
                present == (action.kind != "remove_role"), op in self.remote, {"present": present}
            )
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
        if action.kind not in {
            "reply_message",
            "send_message",
            "open_dm",
            "send_dm",
            "create_emoji",
        }:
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
        from .adapters.channels import CHANNELS, desired

        if action.kind in CHANNELS:
            existing, want = desired(action)
            receipt = existing or receipt
            row = self.channels.setdefault(
                (scope.guild, receipt), {"id": receipt, "guild_id": scope.guild}
            )
            row.update(want)
            if "tags" in want:
                row["available_tags"] = [{"name": name} for name in want["tags"]]
        self.remote[op] = receipt
        if action.kind in {"case_role", "add_roles_bulk", "assign_role", "remove_role"}:
            key = self.membership(scope, action)
            if action.params.get("present", action.kind != "remove_role"):
                self.memberships[key] = op
            else:
                self.memberships.pop(key, None)
        if self.timeout_after:
            raise TimeoutError
        return receipt
