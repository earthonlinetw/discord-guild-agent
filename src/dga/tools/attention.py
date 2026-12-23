"""Agent controls scheduling, not the protected scheduler configuration."""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from ..domain import (
    PRIORITIES,
    Blocked,
    Contract,
    Data,
    Priority,
    Reason,
    Ref,
    Result,
    Scope,
    Snowflake,
    Work,
    instant,
    uid,
)
from ..queue import guard
from ..scheduler import Scheduler, cancel
from ..store import Tx
from .catalog import Catalog, Empty, Spec


class Wake(Contract):
    purpose: Reason
    due_at: str
    context_refs: list[Ref] = Field(default_factory=list, max_length=12)
    priority: Priority = "normal"


class CancelWake(Contract):
    wakeup_id: Ref


class Defer(Contract):
    task_id: Ref
    due_at: str
    reason: Reason


class Reassess(Contract):
    event_refs: list[Ref] = Field(min_length=1, max_length=12)
    purpose: Reason


class Predicate(Contract):
    kind: Literal[
        "message.created",
        "message.edited",
        "message.deleted",
        "channel.updated",
        "role.updated",
        "member.joined",
        "thread.created",
        "guild.updated",
    ]
    message_id: Snowflake | None = None


class Watch(Contract):
    predicate: Predicate
    purpose: Reason
    expires_at: str
    cooldown: int = Field(ge=5, le=86400)


class CancelWatch(Contract):
    watch_id: Ref


class Mode(Contract):
    channel_id: Snowflake
    mode: Literal["focus", "normal", "quiet"]
    expires_at: str
    reason: Reason


class Focus(Contract):
    channel_id: Snowflake
    seconds: int = Field(default=300, ge=30, le=3600)


def register(catalog: Catalog, scheduler: Scheduler) -> None:
    def install(name: str, model: type[Contract], description: str) -> None:
        async def execute(w: Work, a: Data, slot: str) -> Result:
            def handle(t: Tx) -> Result:
                guard(t, w)
                s = w.scope
                lim = catalog.settings.limits
                if name in {"schedule_wakeup", "defer_task", "request_reassessment"}:
                    if name == "defer_task" and a["task_id"] != w.id:
                        raise Blocked("not_found")
                    kind = {
                        "schedule_wakeup": "wake",
                        "defer_task": "resume",
                        "request_reassessment": "reassess",
                    }[name]
                    wake = scheduler.request(
                        t,
                        w,
                        slot,
                        kind,
                        instant(a["due_at"]) if "due_at" in a else t.now + 5,
                        a.get("purpose") or a["reason"],
                        a.get("context_refs") or a.get("event_refs") or [],
                        PRIORITIES[a.get("priority", "normal")],
                    )
                    return Result("success", "scheduled", {"wakeup_id": wake})
                if name == "cancel_wakeup":
                    cancel(t, s, a["wakeup_id"])
                elif name == "list_wakeups":
                    items = t.all(
                        """SELECT id,kind,due,purpose,state FROM wakeups
                           WHERE scope=? AND state='scheduled' ORDER BY due LIMIT 20""",
                        (s.key,),
                    )
                    return Result("success", "upcoming", {"items": items})
                elif name == "cancel_watch":
                    if not t.run(
                        "UPDATE watches SET cancelled=1,generation=generation+1 WHERE id=? AND scope=? AND NOT cancelled",
                        (a["watch_id"], s.key),
                    ):
                        raise Blocked("not_found")
                elif name == "watch_event":
                    expires = instant(a["expires_at"])
                    pred = a["predicate"]
                    if pred["kind"] not in catalog.settings.channel(s).events:
                        raise Blocked("event_unavailable")
                    if not t.now < expires <= t.now + 2592000:
                        raise Blocked("invalid_expiry")
                    if (
                        t.scalar(
                            "SELECT count(*) FROM watches WHERE scope=? AND NOT cancelled AND expires>?",
                            (s.key, t.now),
                        )
                        >= lim.schedule_quota
                    ):
                        raise Blocked("watch_quota")
                    origin = w.id + ":" + slot
                    t.run(
                        """INSERT OR IGNORE INTO watches(id,scope,kind,message_id,purpose,expires,
                           cooldown,next_at,origin,parent) VALUES(?,?,?,?,?,?,?,?,?,?)""",
                        (
                            uid(),
                            s.key,
                            pred["kind"],
                            pred["message_id"],
                            a["purpose"],
                            expires,
                            a["cooldown"],
                            t.now,
                            origin,
                            w.id,
                        ),
                    )
                    return Result(
                        "success",
                        "watching",
                        {"watch_id": t.scalar("SELECT id FROM watches WHERE origin=?", (origin,))},
                    )
                elif name == "set_channel_attention":
                    until = instant(a["expires_at"])
                    if a["channel_id"] != s.channel or not t.now < until <= t.now + 86400:
                        raise Blocked("invalid_focus")
                    t.run(
                        """INSERT INTO attention(scope,mode,until_at) VALUES(?,?,?)
                           ON CONFLICT(scope) DO UPDATE SET mode=excluded.mode,until_at=excluded.until_at""",
                        (s.key, a["mode"], until),
                    )
                t.audit(s.key, "attention_control", w.id, name)
                return Result("success", name)

            return await catalog.store.write(handle)

        catalog.add(
            Spec(
                name,
                "attention",
                description,
                model,
                execute,
                "read" if name == "list_wakeups" else "internal",
                name in {"schedule_wakeup", "defer_task"},
            )
        )

    install(
        "schedule_wakeup", Wake, "Commit a wake even without chat. due_at: ISO 8601 with offset."
    )
    install("defer_task", Defer, "Wait until due_at (ISO 8601 with offset); call alone.")
    install("cancel_wakeup", CancelWake, "Cancel one ordinary wake in this scope.")
    install("list_wakeups", Empty, "List upcoming work in this scope.")
    install("request_reassessment", Reassess, "Reassess evidence later; not a committed wake.")
    install("watch_event", Watch, "Match an event until expiry with a cooldown in seconds.")
    install(
        "cancel_watch", CancelWatch, "Cancel this scope's watch and invalidate pending matches."
    )
    install("set_channel_attention", Mode, "Set a temporary preference, not a permission.")

    async def switch(w: Work, a: Data, slot: str) -> Result:
        source = catalog.settings.channel(w.scope)
        target = Scope(guild=w.scope.guild, agent=w.scope.agent, channel=a["channel_id"])
        if not source.operations or catalog.settings.channel(target).audience != "public":
            raise Blocked("focus_denied")

        def update(tx: Tx) -> Result:
            guard(tx, w)
            until = tx.now + a["seconds"]
            tx.run(
                """INSERT INTO attention(scope,mode,until_at) VALUES(?,'focus',?)
                   ON CONFLICT(scope) DO UPDATE SET mode='focus',until_at=excluded.until_at""",
                (target.key, until),
            )
            tx.audit(w.scope.key, "focus", target.channel, "temporary")
            return Result("success", "temporary_focus", {"until": until})

        return await catalog.store.write(update)

    catalog.add(
        Spec(
            "switch_subscription_channel",
            "routing",
            "Temporarily prioritize a configured public channel without moving its content.",
            Focus,
            switch,
            "internal",
        )
    )
