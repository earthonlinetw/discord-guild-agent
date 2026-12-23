"""Timers and their successors share the same commit."""

from __future__ import annotations

from collections.abc import Callable

from .config import Settings
from .domain import Blocked, Data, Event, Scope, Work, minimize, pack, uid, unpack
from .journal import evidence, record
from .queue import enqueue, guard
from .store import Store, Tx

type TimerHandler = Callable[[Tx, Scope, Data, Data], str | None]


def schedule(
    tx: Tx,
    scope: Scope,
    kind: str,
    origin: str,
    due: float,
    purpose: str,
    *,
    priority: int = 5,
    payload: Data | None = None,
    task: str | None = None,
) -> str:
    existing = tx.one("SELECT id,scope FROM wakeups WHERE origin=?", (origin,))
    if existing:
        if existing["scope"] != scope.key:
            raise Blocked("origin_conflict")
        return str(existing["id"])
    wake = uid()
    tx.run(
        """INSERT INTO wakeups(id,scope,due,kind,purpose,priority,payload,origin,task,created)
           VALUES(?,?,?,?,?,?,?,?,?,?)""",
        (
            wake,
            scope.key,
            due,
            kind,
            minimize(purpose, 480),
            priority,
            pack(payload or {}),
            origin,
            task,
            tx.now,
        ),
    )
    tx.audit(scope.key, "wake", wake, "scheduled")
    return wake


def cancel(tx: Tx, scope: Scope, wake: str) -> None:
    if not tx.run(
        """UPDATE wakeups SET generation=generation+1,state='cancelled'
           WHERE id=? AND scope=? AND state='scheduled' AND kind IN ('wake','resume','reassess')""",
        (wake, scope.key),
    ):
        raise Blocked("not_found")
    tx.audit(scope.key, "wake", wake, "cancelled")


class Scheduler:
    def __init__(self, store: Store, settings: Settings):
        self.store = store
        self.settings = settings
        self.handlers: dict[str, TimerHandler] = {}
        self.maintenance: list[Callable[[Tx], None]] = []

    def request(
        self,
        tx: Tx,
        work: Work,
        slot: str,
        kind: str,
        due: float,
        purpose: str,
        refs: list[str],
        priority: int = 5,
    ) -> str:
        guard(tx, work)
        s = work.scope
        if kind not in {"wake", "resume", "reassess"} or not tx.now < due <= tx.now + 31536000:
            raise Blocked("invalid_schedule")
        if s.case:
            raise Blocked("case_schedule_protected")
        evidence(tx, s, refs)
        depth = int(work.payload.get("depth", 0)) + int(kind == "reassess")
        if depth > self.settings.limits.deferrals:
            raise Blocked("deferral_budget")
        if (
            tx.scalar("SELECT count(*) FROM wakeups WHERE scope=? AND state='scheduled'", (s.key,))
            >= self.settings.limits.schedule_quota
        ):
            raise Blocked("schedule_quota")
        root = tx.scalar("SELECT root FROM tasks WHERE id=?", (work.id,))
        if (
            kind != "resume"
            and tx.scalar(
                "SELECT count(*) FROM wakeups WHERE json_extract(payload,'$.root')=?", (root,)
            )
            >= self.settings.limits.children
        ):
            raise Blocked("child_budget")
        return schedule(
            tx,
            s,
            kind,
            f"{work.id}:{slot}",
            due,
            purpose,
            priority=priority,
            payload={
                "refs": refs,
                "origin_task": work.id,
                "root": root,
                "owner": work.owner,
                "depth": depth,
            },
            task=work.id if kind == "resume" else None,
        )

    def fire(self, tx: Tx, row: Data) -> None:
        scope = Scope.parse(row["scope"])
        self.settings.guild(scope)
        wake = row["id"]
        kind = row["kind"]
        payload = unpack(row["payload"])
        task = None
        if kind == "resume":
            task = row["task"]
            state = tx.scalar("SELECT state FROM tasks WHERE id=? AND scope=?", (task, scope.key))
            if state == "running":
                return
            if state != "waiting":
                raise Blocked("stale_timer")
            tx.run(
                "UPDATE tasks SET state='queued',due=?,updated=?,version=version+1 WHERE id=?",
                (tx.now, tx.now, task),
            )
        elif kind == "wake":
            task = enqueue(
                tx,
                scope,
                "scheduled",
                "wake:" + wake,
                row["purpose"],
                payload.get("refs", []),
                priority=row["priority"],
                owner=payload.get("owner", ""),
                parent=payload.get("origin_task"),
                payload={
                    "wake_id": wake,
                    "wake_generation": row["generation"],
                    "depth": payload.get("depth", 0),
                },
            )
        elif kind in self.handlers:
            task = self.handlers[kind](tx, scope, row, payload)
        else:
            raise Blocked("missing_timer_handler")
        event = Event(
            scope=scope,
            source_key=wake,
            kind="schedule.due",
            source="scheduler",
            at=row["due"],
            cause=wake,
        )
        record(tx, event, "timer", body="", available=tx.now)
        tx.run(
            "UPDATE wakeups SET state='fired',task=?,fired=? WHERE id=? AND state='scheduled'",
            (task, tx.now, wake),
        )
        tx.audit(scope.key, "wake", wake, "fired")

    async def tick(self) -> int:
        def process(tx: Tx) -> int:
            for fn in self.maintenance:
                fn(tx)
            due = tx.all(
                """SELECT * FROM wakeups w WHERE state='scheduled' AND due<=?
                   AND NOT (kind='resume' AND EXISTS(SELECT 1 FROM tasks WHERE id=w.task AND state='running'))
                   ORDER BY due,id LIMIT 100""",
                (tx.now,),
            )
            for row in due:
                tx.run("SAVEPOINT fire")
                try:
                    self.fire(tx, row)
                except Blocked as exc:
                    tx.run("ROLLBACK TO fire")
                    tx.run("UPDATE wakeups SET state='blocked' WHERE id=?", (row["id"],))
                    tx.audit(row["scope"], "wake", row["id"], exc.code)
                tx.run("RELEASE fire")
            return len(due)

        return await self.store.write(process)
