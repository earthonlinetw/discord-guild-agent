"""Fact deduplication does not imply delivery deduplication across recipients."""

from __future__ import annotations

from collections.abc import Callable

from .config import Settings
from .domain import Blocked, Data, Event, Scope, minimize, pack, uid, unpack
from .queue import enqueue
from .store import Store, Tx


def evidence(tx: Tx, scope: Scope, refs: tuple[str, ...] | list[str]) -> list[Data]:
    if not refs:
        return []
    items = tx.all(
        """SELECT DISTINCT e.id,e.kind,e.actor,e.message_id,e.event_at,d.excerpt,d.attachments
           FROM events e JOIN deliveries d ON d.event=e.id
           WHERE d.scope=? AND e.id IN (SELECT value FROM json_each(?))
           AND NOT d.revoked AND d.purpose!='feedback' ORDER BY e.seq""",
        (scope.key, pack(refs)),
    )
    if {r["id"] for r in items} != set(refs):
        raise Blocked("evidence_unavailable")
    return items


def record(
    tx: Tx,
    event: Event,
    purpose: str,
    *,
    body: str,
    available: float,
    expires: float | None = None,
    attachments: bool = False,
) -> tuple[str, bool]:
    s = event.scope
    tx.run(
        """INSERT INTO events(id,guild,channel,actor,kind,source,source_key,event_at,received,
           message_id,correlation,cause,revision,reply_agent)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT DO NOTHING""",
        (
            uid(),
            s.guild,
            s.channel,
            event.actor,
            event.kind,
            event.source,
            event.source_key,
            event.at,
            tx.now,
            event.message_id,
            event.correlation,
            event.cause,
            event.revision,
            event.responder or s.agent,
        ),
    )
    row = tx.require(
        """SELECT id,actor FROM events WHERE guild=? AND channel=? AND source=? AND source_key=?
           AND kind=? AND revision=?""",
        (s.guild, s.channel, event.source, event.source_key, event.kind, event.revision),
    )
    if row["actor"] != event.actor:
        raise Blocked("conflicting_event")
    inserted = tx.run(
        """INSERT INTO deliveries(event,scope,purpose,excerpt,attachments,state,available,expires)
           VALUES(?,?,?,?,?,?,?,?) ON CONFLICT DO NOTHING""",
        (
            row["id"],
            s.key,
            purpose,
            minimize(body, 6000),
            pack(event.attachments if attachments else []),
            "pending" if purpose == "ordinary" else "covered",
            available,
            expires,
        ),
    )
    return row["id"], bool(inserted)


class Journal:
    def __init__(self, store: Store, settings: Settings):
        self.store = store
        self.settings = settings
        self.listeners: list[Callable[[Tx, Event, str], None]] = []

    def ingest(self, tx: Tx, event: Event) -> str | None:
        scope = event.scope
        channel = self.settings.channel(scope)
        if scope.case or event.source != "gateway":
            raise Blocked("invalid_ingress")
        if event.kind in {"message.edited", "message.deleted"} and event.message_id:
            # Retraction must work even if the operator disabled edit/delete
            # notifications. A duplicate observation must not revoke itself.
            tx.run(
                """UPDATE deliveries SET revoked=1,excerpt='',attachments='[]',state='revoked'
                   WHERE event IN (SELECT id FROM events WHERE guild=? AND channel=?
                   AND message_id=? AND event_at<=? AND NOT (kind=? AND revision=? AND source_key=?))""",
                (
                    scope.guild,
                    scope.channel,
                    event.message_id,
                    event.at,
                    event.kind,
                    event.revision,
                    event.source_key,
                ),
            )
        if event.kind not in channel.events and not event.direct and not event.own:
            return None
        limits = self.settings.limits
        purpose = "feedback" if event.own else "direct" if event.direct else "ordinary"
        event_id, fresh = record(
            tx,
            event,
            purpose,
            body=event.text if channel.content and not event.own else "",
            available=tx.now + min(limits.coalesce, limits.max_age),
            expires=tx.now + limits.event_ttl,
            attachments=channel.attachments and not event.own,
        )
        if not fresh or event.own:
            return event_id
        for listener in self.listeners:
            listener(tx, event, event_id)
        if event.kind == "message.created" and event.actor:
            old = tx.one(
                """SELECT id,refs FROM tasks WHERE scope=? AND owner=? AND kind='direct'
                   AND state='queued' AND attempt=0 AND due>? AND held=0 AND json_array_length(refs)<?
                   ORDER BY created DESC LIMIT 1""",
                (scope.key, event.actor, tx.now, limits.batch),
            )
            if old:
                tx.run(
                    "UPDATE tasks SET refs=?,version=version+1 WHERE id=?",
                    (pack([*unpack(old["refs"]), event_id]), old["id"]),
                )
                tx.run(
                    "UPDATE deliveries SET state='covered' WHERE event=? AND scope=?",
                    (event_id, scope.key),
                )
                return event_id
        if event.direct:
            primary = tx.scalar("SELECT reply_agent FROM events WHERE id=?", (event_id,))
            enqueue(
                tx,
                scope,
                "direct",
                f"direct:{scope.key}:{event_id}",
                "Assess the directed request and respond appropriately.",
                [event_id],
                owner=event.actor or "",
                priority=15,
                due=tx.now + limits.direct_window,
                payload={"reply_owner": primary, "message_id": event.message_id},
            )
        elif (
            tx.scalar(
                """SELECT count(*) FROM deliveries d JOIN events e ON e.id=d.event
               WHERE e.guild=? AND d.state='pending'""",
                (scope.guild,),
            )
            > limits.backlog
        ):
            tx.run(
                "UPDATE deliveries SET state='shed',excerpt='',attachments='[]' WHERE event=? AND scope=?",
                (event_id, scope.key),
            )
            tx.audit(scope.key, "attention", event_id, "shed")
        return event_id

    async def accept(self, event: Event) -> str | None:
        return await self.store.write(lambda tx: self.ingest(tx, event))

    async def observe(self, guild: str, resource: str, kind: str, fields: Data) -> None:
        if guild not in self.settings.guilds:
            raise Blocked("scope_denied")
        await self.store.write(
            lambda tx: tx.run(
                """INSERT INTO world VALUES(?,?,?,?,?,1,0) ON CONFLICT(guild,resource)
               DO UPDATE SET snapshot=excluded.snapshot,kind=excluded.kind,
               observed=excluded.observed,version=world.version+1,stale=0""",
                (guild, resource, kind, pack(fields), tx.now),
            )
        )
