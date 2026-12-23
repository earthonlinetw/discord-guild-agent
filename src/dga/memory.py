"""Source-linked, revocable keyword retrieval. No implicit promotion to policy."""

from __future__ import annotations

import re
from typing import Literal

from pydantic import Field

from .context import Block
from .domain import (
    Blocked,
    Contract,
    Data,
    Reason,
    Ref,
    Result,
    Scope,
    Work,
    minimize,
    pack,
    uid,
    unpack,
)
from .journal import evidence
from .queue import guard
from .runtime import Runtime
from .store import Tx
from .tools.catalog import Reference, Spec


class Note(Contract):
    category: Literal["fact", "decision", "summary", "commitment"]
    key: str = Field(min_length=1, max_length=100)
    value: Reason
    event_refs: list[Ref] = Field(min_length=1, max_length=8)


class Recall(Contract):
    query: str = Field(min_length=1, max_length=120)
    limit: int = Field(default=5, ge=1, le=12)


def terms(text: str) -> set[str]:
    tokens = set(re.findall(r"[a-z0-9_]{2,}", text.casefold()))
    for part in re.findall(r"[\u3400-\u9fff]+", text):
        tokens.update(part[i : i + 2] for i in range(max(len(part) - 1, 1)))
    return tokens


def lookup(tx: Tx, scope: Scope, query: str, limit: int = 5) -> list[Data]:
    words = terms(query)
    rows = tx.all(
        """SELECT id,kind,title,body,refs,created FROM notes n
           WHERE scope=? AND expires>? AND NOT EXISTS (
               SELECT 1 FROM json_each(n.refs) ref WHERE NOT EXISTS (
                 SELECT 1 FROM deliveries d WHERE d.scope=n.scope AND d.event=ref.value AND NOT d.revoked
               )
           ) ORDER BY created DESC LIMIT 200""",
        (scope.key, tx.now),
    )
    scored = [(len(words & terms(r["title"] + " " + r["body"])), r) for r in rows]
    return [r for score, r in sorted(scored, key=lambda x: x[0], reverse=True) if score][:limit]


class Memory:
    def __init__(self, runtime: Runtime):
        self.runtime = runtime
        self.store = runtime.store
        runtime.retrievers.append(self.retrieve)
        runtime.catalog.add(
            Spec(
                "store_memory",
                "memory",
                "Save a scoped note citing source events, never protected policy.",
                Note,
                self.store_note,
                "internal",
            )
        )
        runtime.catalog.add(
            Spec(
                "recall_memory",
                "memory",
                "Look up relevant notes in this scope.",
                Recall,
                self.recall,
            )
        )
        runtime.catalog.add(
            Spec(
                "delete_memory",
                "memory",
                "Delete a note in this scope.",
                Reference,
                self.delete,
                "internal",
            )
        )

    def retrieve(self, t: Tx, w: Work) -> list[Block]:
        s = w.scope
        if s.case:
            return []
        query = w.goal + " " + " ".join(e["excerpt"] for e in evidence(t, s, w.refs))
        blocks = [Block.evidence(s, "note", r["id"], r, 50) for r in lookup(t, s, query)]
        recent = t.all(
            """SELECT e.id,e.kind,e.event_at,d.excerpt FROM deliveries d JOIN events e ON e.id=d.event
               JOIN sessions x ON x.scope=d.scope WHERE d.scope=? AND NOT d.revoked
               AND e.kind IN ('message.created','agent.reply') AND e.received>x.cleared AND d.excerpt!=''
               AND (e.cause IS NULL OR e.cause!=?)
               AND d.event NOT IN (SELECT value FROM json_each(?))
               ORDER BY e.seq DESC LIMIT 8""",
            (s.key, w.id, pack(w.refs)),
        )
        blocks.extend(
            Block.evidence(
                s,
                "conversation",
                r["id"],
                {"kind": r["kind"], "text": r["excerpt"][:500], "at": r["event_at"]},
                40,
            )
            for r in reversed(recent)
        )
        return blocks

    async def store_note(self, w: Work, args: Data, slot: str) -> Result:
        def save(tx: Tx) -> Result:
            guard(tx, w)
            evidence(tx, w.scope, args["event_refs"])
            origin = w.id + ":" + slot
            tx.run(
                """INSERT INTO notes VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(scope,kind,title)
                   DO UPDATE SET body=excluded.body,refs=excluded.refs,created=excluded.created,
                   expires=excluded.expires,origin=excluded.origin""",
                (
                    uid(),
                    w.scope.key,
                    args["category"],
                    minimize(args["key"]),
                    minimize(args["value"]),
                    pack(args["event_refs"]),
                    tx.now,
                    tx.now + self.runtime.settings.limits.retention_days * 86400,
                    origin,
                ),
            )
            return Result(
                "success",
                "noted",
                {"ref": tx.scalar("SELECT id FROM notes WHERE origin=?", (origin,))},
            )

        return await self.store.write(save)

    async def recall(self, w: Work, args: Data, slot: str) -> Result:
        def read(t: Tx) -> Result:
            guard(t, w)
            rows = lookup(t, w.scope, args["query"], args["limit"])
            for row in rows:
                t.link(w.id, unpack(row["refs"]))
            return Result("success", "scoped_notes", {"notes": rows})

        return await self.store.write(read)

    async def delete(self, w: Work, args: Data, slot: str) -> Result:
        def remove(tx: Tx) -> None:
            guard(tx, w)
            if not tx.run("DELETE FROM notes WHERE id=? AND scope=?", (args["ref"], w.scope.key)):
                raise Blocked("not_found")

        await self.store.write(remove)
        return Result("success", "deleted")
