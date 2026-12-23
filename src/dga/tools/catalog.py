from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Literal

from pydantic import Field, ValidationError

from ..domain import Blocked, Contract, Data, Interrupted, Reason, Ref, Result, Work, pack, unpack
from ..effects import Effects
from ..journal import evidence
from ..queue import checkpoint, guard
from ..store import Tx

type ToolHandler = Callable[[Work, Data, str], Awaitable[Result]]
type Impact = Literal[
    "read", "internal", "publish", "mutate", "privilege", "destructive", "disclose"
]


class Empty(Contract):
    pass


class Discovery(Contract):
    query: str = Field(default="", max_length=64)
    group: str = Field(default="", max_length=32)
    cursor: int = Field(default=0, ge=0, le=500)


class Reference(Contract):
    ref: Ref


class ContextRef(Reference):
    offset: int = Field(default=0, ge=0, le=256000)
    limit: int = Field(default=1200, ge=1, le=1600)


class Explanation(Contract):
    reason: Reason


class Plan(Contract):
    steps: list[Reason] = Field(min_length=1, max_length=8)
    success: Reason


@dataclass(frozen=True, slots=True)
class Spec:
    name: str
    group: str
    description: str
    args: type[Contract]
    invoke: ToolHandler
    impact: Impact = "read"
    core: bool = False
    timeout: float = 20
    version: int = 1

    def schema(self) -> Data:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.args.model_json_schema(),
            },
        }

    def descriptor(self) -> Data:
        return {
            "name": self.name,
            "group": self.group,
            "description": self.description,
            "impact": self.impact,
            "version": self.version,
            "timeout": self.timeout,
            "result": "Result/v1",
            "scope": "current",
            "retry": "read" if self.impact == "read" else "reconcile",
        }


class Catalog:
    def __init__(self, effects: Effects):
        self.effects = effects
        self.store = effects.store
        self.settings = effects.settings
        self.tools: dict[str, Spec] = {}
        self.add(
            Spec(
                "get_state",
                "core",
                "Inspect this scope's last observation and outstanding obligations.",
                Empty,
                self.state,
                core=True,
            )
        )
        self.add(
            Spec(
                "discover_tools",
                "core",
                "Load matching tool schemas for the next round.",
                Discovery,
                self.discover,
                core=True,
            )
        )
        self.add(
            Spec(
                "show_task",
                "core",
                "Inspect goal, checkpoint and evidence references.",
                Empty,
                self.show,
                core=True,
            )
        )
        self.add(
            Spec(
                "get_context",
                "core",
                "Read an authorized event or large tool result by ref, optionally by character offset.",
                ContextRef,
                self.retrieve,
                core=True,
            )
        )
        self.add(
            Spec(
                "record_plan",
                "core",
                "Record steps and a verifiable success condition.",
                Plan,
                self.plan,
                "internal",
                True,
            )
        )
        self.add(
            Spec(
                "skip_response",
                "core",
                "Resolve without public activity.",
                Explanation,
                self.skip,
                core=True,
            )
        )

    def add(self, spec: Spec) -> None:
        if spec.name in self.tools:
            raise ValueError("duplicate tool")
        self.tools[spec.name] = spec

    def permitted(self, work: Work, spec: Spec) -> bool:
        guild = self.settings.guild(work.scope)
        if spec.group == "receipts":
            return False  # Explicit opt-in outbox only. Never model-discoverable.
        if spec.group == "media" and not self.settings.channel(work.scope).attachments:
            return False
        if spec.impact == "destructive" and spec.name not in guild.destructive:
            return False
        if spec.group == "council" and (not guild.council or work.kind in {"delegate", "council"}):
            return False
        if (
            work.kind in {"delegate", "council"}
            or work.payload.get("reply_owner", work.scope.agent) != work.scope.agent
        ) and spec.impact != "read":
            return False
        if work.scope.case and spec.group not in {"core", "cases", "artifacts"}:
            return False
        if (
            spec.group
            not in {"core", "attention", "memory", "artifacts", "web", "skills", "cases", "council"}
            and spec.name not in guild.tools
        ):
            return False
        if spec.group == "artifacts" and not self.settings.files.enabled:
            return False
        if spec.group == "web" and not self.settings.channel(work.scope).research:
            return False
        return spec.impact == "read" or guild.mode != "observe_only"

    def schemas(self, work: Work, loaded: list[str]) -> list[Data]:
        return [
            s.schema()
            for s in self.tools.values()
            if (s.core or s.name in loaded) and self.permitted(work, s)
        ]

    async def execute(self, work: Work, call: Data, slot: str, loaded: list[str]) -> Result:
        import asyncio

        try:
            await self.effects.access(work)
            fn = call["function"]
            spec = self.tools.get(fn["name"])
            if spec is None:
                return Result("failed", "unknown_tool")
            if not self.permitted(work, spec) or not (spec.core or spec.name in loaded):
                return Result("blocked", "tool_unavailable")
            args = spec.args.model_validate(unpack(fn["arguments"])).model_dump()
            async with asyncio.timeout(spec.timeout):
                return await spec.invoke(work, args, slot)
        except Interrupted:
            raise
        except Blocked as exc:
            return Result("blocked", exc.code, retry_after=exc.retry_after)
        except (ValueError, TypeError, KeyError, RecursionError, ValidationError):
            return Result("failed", "invalid_arguments")
        except TimeoutError:
            return Result("unknown", "tool_timeout")
        except Exception:
            return Result("failed", "tool_failed")

    async def discover(self, work: Work, args: Data, slot: str) -> Result:
        query = args["query"].casefold()
        found = [
            s
            for s in self.tools.values()
            if not s.core
            and self.permitted(work, s)
            and (not args["group"] or s.group == args["group"])
            and query in f"{s.name} {s.group} {s.description}".casefold()
        ]
        page = found[args["cursor"] : args["cursor"] + 6]
        return Result(
            "success",
            "catalog",
            {
                "tools": [s.descriptor() for s in page],
                "load": [s.name for s in page],
                "total": len(found),
            },
        )

    async def show(self, work: Work, args: Data, slot: str) -> Result:
        row = await self.store.read(lambda tx: guard(tx, work))
        return Result(
            "success",
            "task",
            {
                "id": work.id,
                "goal": work.goal,
                "event_ids": list(work.refs),
                "checkpoint": unpack(row["checkpoint"]),
            },
        )

    async def state(self, work: Work, args: Data, slot: str) -> Result:
        def read(tx: Tx) -> Data:
            guard(tx, work)
            s = work.scope
            channel = tx.one(
                "SELECT snapshot,observed,stale,version FROM world WHERE guild=? AND resource=?",
                (s.guild, s.channel),
            )
            if channel:
                view = unpack(channel.pop("snapshot"))
                channel.update(
                    {k: view[k] for k in ("type", "nsfw", "parent_id", "tags") if k in view}
                )
            return {
                "scope": s.key,
                "channel": channel,
                "policy_version": self.settings.guild(s).policy_version,
                "wakes": tx.all(
                    "SELECT id,kind,due FROM wakeups WHERE scope=? AND state='scheduled' ORDER BY due LIMIT 8",
                    (s.key,),
                ),
                "watches": tx.all(
                    "SELECT id,kind,expires FROM watches WHERE scope=? AND NOT cancelled AND expires>? LIMIT 8",
                    (s.key, tx.now),
                ),
            }

        return Result("success", "scoped_state", await self.store.read(read))

    async def retrieve(self, work: Work, args: Data, slot: str) -> Result:
        def read(tx: Tx) -> Data:
            guard(tx, work)
            ref = args["ref"]
            start, end = args["offset"], args["offset"] + args["limit"]
            output = tx.scalar(
                "SELECT body FROM tool_outputs WHERE id=? AND task=? AND scope=? AND expires>?",
                (ref, work.id, work.scope.key, tx.now),
            )
            if output is not None:
                return {
                    "ref": ref,
                    "text": output[start:end],
                    "next_offset": end if len(output) > end else None,
                }
            tx.link(work.id, [args["ref"]])
            row = evidence(tx, work.scope, [ref])[0]
            text = row["excerpt"]
            row.update(excerpt=text[start:end], next_offset=end if len(text) > end else None)
            return row

        return Result("success", "evidence", await self.store.write(read))

    async def plan(self, work: Work, args: Data, slot: str) -> Result:
        if len(pack(args).encode()) > 4096:
            raise Blocked("plan_too_large")
        await self.store.write(lambda tx: checkpoint(tx, work, plan=args))
        return Result("success", "plan_saved")

    async def skip(self, work: Work, args: Data, slot: str) -> Result:
        return Result("success", "abstained")
