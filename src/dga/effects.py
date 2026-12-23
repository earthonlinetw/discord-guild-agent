"""Durable effect identities, bounded admission, and read-back before retry."""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Protocol
from weakref import WeakValueDictionary

from .config import Guild
from .domain import Blocked, Data, Result, Scope, Work, pack, uid, unpack
from .queue import Queue, guard
from .store import Tx


@dataclass(frozen=True, slots=True)
class Action:
    kind: str
    target: str
    params: Data

    @property
    def fingerprint(self) -> str:
        # Only the digest is kept in the audit store. A scoped turn or case
        # supplies the original intent during recovery, never model call IDs.
        import json

        return hashlib.sha256(
            json.dumps([self.kind, self.target, self.params], sort_keys=True).encode()
        ).hexdigest()


@dataclass(frozen=True, slots=True)
class Observation:
    satisfied: bool = False
    attributed: bool = False
    values: Data = field(default_factory=dict)
    retry_safe: bool = False

    def safe(self) -> Data:
        # No raw Discord response, URL, user text, or bearer capability here.
        keys = {
            "id",
            "parent_id",
            "type",
            "nsfw",
            "role_id",
            "present",
            "permissions",
            "position",
            "member_id",
            "state_version",
            "channel_id",
            "count",
            "allow",
            "deny",
        }
        return {
            k: v
            for k, v in self.values.items()
            if k in keys
            and (v is None or isinstance(v, (int, bool)) or isinstance(v, str) and v.isdecimal())
        }


def check_role(g: Guild, action: Action, obs: Observation) -> None:
    a = action.params
    option = g.roles.get(a["option"])
    if not option or a["role_id"] != option.role_id or option.role_id in g.protected_roles:
        raise Blocked("role_not_allowed")
    state = obs.values
    if (
        state.get("role_id") != option.role_id
        or state.get("member_id") != a["member_id"]
        or a["member_id"] in g.operators
        or not state.get("can_manage")
        or not state.get("assignable")
        or not state.get("safe_overwrites")
        or state.get("protected", True)
    ):
        raise Blocked("role_hierarchy_or_scope")
    bits = state.get("permissions")
    if not isinstance(bits, int) or bits < 0 or bits & ~option.permission_ceiling:
        raise Blocked("permission_drift")
    if bits & 8 and not option.allow_administrator:
        raise Blocked("administrator_not_delegated")


class Transport(Protocol):
    live: bool

    async def access(self, scope: Scope, owner: str) -> bool: ...
    async def inspect(self, scope: Scope, action: Action, op: str, receipt: str) -> Observation: ...
    async def dispatch(self, scope: Scope, action: Action, op: str) -> str: ...
    async def query(self, scope: Scope, kind: str, params: Data) -> Data: ...
    async def attachment(
        self, scope: Scope, message: str, attachment: str, limit: int
    ) -> tuple[str, str, bytes]: ...


class Rejected(Blocked):
    """Confirmed non-execution only, e.g. Discord rejected an invalid request."""


def charge(tx: Tx, work: Work, queue: Queue, *, mutation: bool = False) -> None:
    guard(tx, work)
    cap = queue.settings.limits
    if not tx.run(
        """UPDATE runs SET requests=requests+1,mutations=mutations+?
           WHERE id=? AND requests<? AND mutations+?<=?""",
        (int(mutation), work.run, cap.requests, int(mutation), cap.mutations),
    ):
        raise Blocked("request_budget")


class Effects:
    def __init__(self, queue: Queue, transport: Transport):
        self.queue = queue
        self.store = queue.store
        self.settings = queue.settings
        self.transport = transport
        self._locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()
        self.authorized: set[str] = set()

    def allowed(self, work: Work, action: Action) -> None:
        s = work.scope
        cfg = self.settings
        guild = cfg.guild(s)
        if cfg.deployment == "shadow" or guild.mode != "autonomous":
            raise Blocked("read_only")
        if self.transport.live:
            if (
                cfg.deployment != "live"
                or s.guild not in cfg.armed_guilds
                or s.guild not in self.authorized
            ):
                raise Blocked("unarmed")
        elif cfg.deployment != "simulation":
            raise Blocked("invalid_transport")
        if (
            work.kind in {"delegate", "council"}
            or work.payload.get("reply_owner", s.agent) != s.agent
        ):
            raise Blocked("read_only")
        if action.kind == "operator_sync":
            if work.kind != "operator_sync" or action.target != s.guild or s.case:
                raise Blocked("protected_control")
        elif action.kind in {"send_dm", "open_dm"}:
            if (
                work.kind != "notify"
                or not s.case
                or not work.owner
                or action.params.get("recipient") != work.owner
                or "send_dm" not in guild.tools
            ):
                raise Blocked("consent_required")
        elif action.kind in {"reply_message", "send_message"}:
            if s.case or not cfg.channel(s).publish or action.target != s.channel:
                raise Blocked("publication_denied")
        elif action.kind == "case_role":
            if (
                not s.case
                or work.kind not in {"grant", "revoke"}
                or action.params["member_id"] != work.owner
                or action.params["present"] != (work.kind == "grant")
            ):
                raise Blocked("invalid_role_action")
        elif action.kind not in guild.tools or s.case:
            raise Blocked("capability_denied")
        elif (
            action.kind
            not in {"add_reaction", "create_thread", "edit_message", "create_forum_post"}
            and not cfg.channel(s).operations
        ):
            raise Blocked("operations_channel_required")

    async def access(self, work: Work) -> None:
        self.settings.guild(work.scope)
        await self.store.read(lambda tx: guard(tx, work))
        if not await self.transport.access(work.scope, work.owner):
            raise Blocked("access_revoked")

    async def perform(
        self,
        work: Work,
        slot: str,
        action: Action,
        *,
        validate: Callable[[Tx], None] | None = None,
    ) -> Result:
        self.allowed(work, action)
        resource = f"{work.scope.guild}:{action.target}"
        if action.kind in {"send_message", "reply_message"}:
            resource += f":{work.id}:{slot}"
        lock = self._locks.setdefault(resource, asyncio.Lock())
        async with lock:
            return await self._execute(work, slot, action, resource, validate)

    async def _execute(
        self,
        work: Work,
        slot: str,
        action: Action,
        resource: str,
        validate: Callable[[Tx], None] | None,
    ) -> Result:
        key = f"{work.id}:{slot}"
        s = work.scope
        await self.access(work)
        prior = await self.store.read(
            lambda tx: tx.one("SELECT * FROM effects WHERE logical_key=?", (key,))
        )
        if prior and prior["desired"] != action.fingerprint:
            raise Blocked("intent_changed")
        if prior and prior["state"] == "verified":
            return Result(
                "already_satisfied",
                prior["code"],
                unpack(prior["observed"]),
                prior["id"],
                verified=True,
            )
        op = prior["id"] if prior else uid()
        await self.store.write(lambda tx: charge(tx, work, self.queue))
        observed = await self.transport.inspect(s, action, op, prior["receipt"] if prior else "")
        if action.kind == "case_role":
            check_role(self.settings.guild(s), action, observed)
            if validate is None:
                raise Blocked("case_binding_required")
        uncertain = prior and prior["state"] in {"dispatching", "unknown"}

        def prepare(tx: Tx) -> None:
            guard(tx, work)
            if validate:
                validate(tx)
            if tx.scalar(
                "SELECT 1 FROM effects WHERE resource=? AND id!=? AND state IN ('dispatching','prepared','unknown')",
                (resource, op),
            ):
                raise Blocked("resource_unsettled")
            tx.run(
                """INSERT OR IGNORE INTO effects(id,logical_key,task,scope,resource,kind,desired,
                   before_state,state,created,updated) VALUES(?,?,?,?,?,?,?,?,'prepared',?,?)""",
                (
                    op,
                    key,
                    work.id,
                    s.key,
                    resource,
                    action.kind,
                    action.fingerprint,
                    pack(observed.safe()),
                    tx.now,
                    tx.now,
                ),
            )
            tx.step(work.run, "plan", action.kind, op)

        await self.store.write(prepare)
        if observed.satisfied:
            code = (
                "attributed"
                if observed.attributed
                else "unattributed"
                if uncertain
                else "preexisting"
            )
            return await self._settle(work, op, "", "verified", code, observed)
        if uncertain and not observed.retry_safe:
            return await self._settle(work, op, "", "unknown", "reconciliation_required", observed)

        attempt = uid()

        def admit(tx: Tx) -> None:
            charge(tx, work, self.queue, mutation=True)
            if validate:
                validate(tx)
            tx.run("UPDATE effects SET state='dispatching',updated=? WHERE id=?", (tx.now, op))
            tx.run(
                "INSERT INTO attempts VALUES(?,?,?,?,NULL,'dispatching')",
                (attempt, op, work.run, tx.now),
            )
            tx.step(work.run, "act", action.kind, op)

        async with self.queue.barrier:
            try:
                self.allowed(work, action)
                await self.store.write(admit)
            except Blocked:
                await self.store.write(
                    lambda tx: tx.run(
                        """UPDATE effects SET state='confirmed_failed',code='not_admitted',updated=?
                       WHERE id=? AND state='prepared'""",
                        (tx.now, op),
                    )
                )
                raise
            pending = asyncio.create_task(self.transport.dispatch(s, action, op))
        receipt = ""
        try:
            receipt = await pending
        except Rejected as exc:
            return await self._settle(
                work, op, attempt, "confirmed_failed", exc.code, observed, exc.retry_after
            )
        except asyncio.CancelledError:
            await self._settle(work, op, attempt, "unknown", "interrupted", observed)
            raise
        except Exception:
            # Connection loss is not evidence that the action failed.
            pass
        if receipt and (
            receipt == "ack"
            or (len(receipt) <= 20 and receipt.isdecimal())
            or (
                action.kind == "create_invite"
                and len(receipt) == 24
                and all(c in "abcdef0123456789" for c in receipt)
            )
        ):
            await self.store.write(
                lambda t: t.run(
                    """UPDATE effects SET receipt=? WHERE id=? AND state='dispatching'
                   AND EXISTS (SELECT 1 FROM tasks WHERE id=? AND generation=?)""",
                    (receipt, op, work.id, work.generation),
                )
            )
        try:
            current = await self.transport.inspect(s, action, op, receipt)
            if action.kind == "case_role":
                check_role(self.settings.guild(s), action, current)
        except Exception:
            current = Observation()
        if current.satisfied:
            return await self._settle(
                work,
                op,
                attempt,
                "verified",
                "attributed" if current.attributed else "unattributed",
                current,
            )
        return await self._settle(work, op, attempt, "unknown", "reconciliation_required", current)

    async def _settle(
        self,
        work: Work,
        op: str,
        attempt: str,
        state: str,
        code: str,
        observation: Observation,
        retry_after: float = 0,
    ) -> Result:
        data = observation.safe()

        def settle(tx: Tx) -> None:
            # In-flight results still need recording after stop. A newer lease,
            # however, owns reconciliation and must never be overwritten.
            if not tx.scalar(
                "SELECT 1 FROM tasks WHERE id=? AND generation=? AND state='running' AND lease>?",
                (work.id, work.generation, tx.now),
            ):
                raise Blocked("lease_lost")
            if attempt:
                tx.run("UPDATE attempts SET ended=?,outcome=? WHERE id=?", (tx.now, state, attempt))
            tx.run(
                "UPDATE effects SET state=?,observed=?,code=?,updated=? WHERE id=?",
                (state, pack(data), code, tx.now, op),
            )
            tx.step(work.run, "verify", code, op)
            tx.audit(work.scope.key, "effect", op, state)

        await self.store.write(settle)
        if state == "verified":
            return Result(
                "success" if attempt else "already_satisfied", code, data, op, verified=True
            )
        return Result("unknown" if state == "unknown" else "failed", code, data, op, retry_after)
