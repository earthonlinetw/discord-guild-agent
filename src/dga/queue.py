"""Claim work durably, not by draining a process-local asyncio queue."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence

from .config import Settings
from .domain import Blocked, Data, Interrupted, Outcome, Scope, Work, minimize, pack, uid, unpack
from .store import Store, Tx

type Handler = Callable[[Work], Awaitable[Outcome]]
TERMINAL = ("cancelled", "completed", "failed")


def enqueue(
    tx: Tx,
    scope: Scope,
    kind: str,
    origin: str,
    goal: str,
    refs: Sequence[str] = (),
    *,
    owner: str = "",
    priority: int = 5,
    payload: Data | None = None,
    due: float | None = None,
    parent: str | None = None,
    deadline: float | None = None,
) -> str:
    prior = tx.one("SELECT id,scope FROM tasks WHERE origin=?", (origin,))
    if prior:
        if prior["scope"] != scope.key:
            raise Blocked("origin_conflict")
        return str(prior["id"])
    task = uid()
    root = task
    if parent:
        root = tx.require("SELECT root FROM tasks WHERE id=? AND scope=?", (parent, scope.key))[
            "root"
        ]
    tx.run(
        "INSERT OR IGNORE INTO sessions(id,scope,created) VALUES(?,?,?)", (uid(), scope.key, tx.now)
    )
    session = tx.scalar("SELECT id FROM sessions WHERE scope=?", (scope.key,))
    tx.run(
        """INSERT INTO tasks(id,session,guild,agent,scope,owner,kind,goal,refs,payload,priority,
           parent,root,origin,state,due,deadline,created,updated)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,'queued',?,?,?,?)""",
        (
            task,
            session,
            scope.guild,
            scope.agent,
            scope.key,
            owner,
            kind,
            minimize(goal, 480),
            pack(list(refs)),
            pack(payload or {}),
            priority,
            parent,
            root,
            origin,
            tx.now if due is None else due,
            deadline,
            tx.now,
            tx.now,
        ),
    )
    tx.link(task, refs)
    if parent:
        tx.run(
            "INSERT OR IGNORE INTO dependencies SELECT ?,event FROM dependencies WHERE task=?",
            (task, parent),
        )
    tx.audit(scope.key, "task", task, "queued")
    return task


def guard(tx: Tx, work: Work) -> Data:
    row = tx.one(
        "SELECT * FROM tasks WHERE id=? AND generation=? AND state='running' AND lease>?",
        (work.id, work.generation, tx.now),
    )
    if not row:
        raise Interrupted("lease_lost")
    if row["cancel_requested"]:
        raise Interrupted("cancelled")
    if row["held"]:
        raise Interrupted("paused")
    if tuple(unpack(row["refs"])) != work.refs:
        raise Interrupted("new_evidence")
    stop, version = tx.controls(work.scope.guild, work.scope.agent)
    if stop or version != work.control:
        raise Interrupted("stopped")
    if row["deadline"] is not None and row["deadline"] <= tx.now:
        raise Interrupted("deadline")
    if tx.scalar(
        """SELECT 1 FROM dependencies x JOIN deliveries d ON d.event=x.event
           WHERE x.task=? AND d.scope=? AND d.revoked=1 LIMIT 1""",
        (work.id, work.scope.key),
    ):
        raise Interrupted("evidence_revoked")
    if (wake := work.payload.get("wake_id")) and not tx.scalar(
        "SELECT 1 FROM wakeups WHERE id=? AND generation=? AND state='fired'",
        (wake, work.payload["wake_generation"]),
    ):
        raise Interrupted("wake_invalid")
    if (watch := work.payload.get("watch")) and not tx.scalar(
        """SELECT 1 FROM watches WHERE id=? AND generation=? AND NOT cancelled
           AND expires>? AND scope=?""",
        (watch, work.payload["generation"], tx.now, work.scope.key),
    ):
        raise Interrupted("watch_invalid")
    return row


def checkpoint(tx: Tx, work: Work, **values: object) -> None:
    row = guard(tx, work)
    state = {**unpack(row["checkpoint"]), **values}
    tx.run("UPDATE tasks SET checkpoint=?,updated=? WHERE id=?", (pack(state), tx.now, work.id))


class Queue:
    def __init__(self, store: Store, settings: Settings):
        self.store = store
        self.settings = settings
        self.handlers: dict[str, Handler] = {}
        # Serialize only the last admission check & handoff, never the remote wait.
        self.barrier = asyncio.Lock()

    async def control(self, target: str, stop: bool) -> None:
        allowed = {"*", *self.settings.guilds}
        allowed.update(f"{k}:{a}" for k, g in self.settings.guilds.items() for a in g.agents)
        if target not in allowed:
            raise Blocked("not_found")

        def change(tx: Tx) -> None:
            if not stop and tx.scalar("SELECT value FROM meta WHERE key='restore_hold'") == "1":
                raise Blocked("restore_review_required")
            tx.run(
                """INSERT INTO controls(target,stopped,generation,changed) VALUES(?,?,1,?)
                   ON CONFLICT(target) DO UPDATE SET draining=0,stopped=excluded.stopped,
                   generation=generation+CASE WHEN stopped=1 OR excluded.stopped=1 THEN 1 ELSE 0 END,
                   changed=excluded.changed""",
                (target, int(stop), tx.now),
            )
            tx.audit(target, "control", target, "stopped" if stop else "resumed")

        async with self.barrier:
            await self.store.write(change)

    async def drain(self, target: str) -> None:
        """Do not invalidate active work or allow drain to clear a stronger stop."""

        def change(tx: Tx) -> None:
            tx.run(
                """INSERT INTO controls(target,draining,changed) VALUES(?,1,?)
                   ON CONFLICT(target) DO UPDATE SET draining=1,changed=excluded.changed""",
                (target, tx.now),
            )
            tx.audit(target, "control", target, "draining")

        async with self.barrier:
            await self.store.write(change)

    async def manage(
        self, scope: Scope, task: str, action: str, *, owner: str | None = None
    ) -> str:
        """Owner restrictions are additional to, never instead of, scope."""
        self.settings.guild(scope)

        def change(tx: Tx) -> str:
            row = tx.require("SELECT * FROM tasks WHERE id=? AND scope=?", (task, scope.key))
            if owner is not None and (not owner or owner != row["owner"]):
                raise Blocked("not_found")
            if row["state"] in TERMINAL or row["cancel_requested"]:
                raise Blocked("terminal")
            if row["kind"] in {"grant", "review", "revoke", "council"} and owner is not None:
                raise Blocked("protected_obligation")
            if action == "cancel":
                pending = row["state"] == "running"
                tx.run(
                    """UPDATE tasks SET cancel_requested=1,state=?,updated=?,version=version+1
                       WHERE id=?""",
                    ("running" if pending else "cancelled", tx.now, task),
                )
                tx.run(
                    "UPDATE wakeups SET state='cancelled',generation=generation+1 "
                    "WHERE task=? AND kind='resume' AND state='scheduled'",
                    (task,),
                )
                code = "cancel_requested" if pending else "cancelled"
            elif action == "pause":
                tx.run(
                    "UPDATE tasks SET held=1,version=version+1,updated=? WHERE id=?", (tx.now, task)
                )
                code = "pause_requested" if row["state"] == "running" else "paused"
            elif action == "resume" and row["state"] != "running":
                tx.run(
                    """UPDATE tasks SET held=0,state='queued',due=max(due,?),updated=?,version=version+1
                       WHERE id=?""",
                    (tx.now, tx.now, task),
                )
                tx.run(
                    "UPDATE wakeups SET state='cancelled',generation=generation+1 "
                    "WHERE task=? AND kind='resume' AND state='scheduled'",
                    (task,),
                )
                code = "queued"
            else:
                raise Blocked("invalid_transition")
            tx.audit(scope.key, "task", task, code)
            return code

        async with self.barrier:
            return await self.store.write(change)

    def recover(self, tx: Tx) -> int:
        expired = tx.all("SELECT * FROM tasks WHERE state='running' AND lease<=?", (tx.now,))
        for row in expired:
            task = row["id"]
            tx.run(
                """UPDATE runs SET state='interrupted',code='lease_expired',ended=?
                   WHERE task=? AND state='running'""",
                (tx.now, task),
            )
            tx.run(
                """UPDATE effects SET state='unknown',code='interrupted',updated=?
                   WHERE task=? AND state='dispatching'""",
                (tx.now, task),
            )
            tx.run(
                """UPDATE attempts SET outcome='unknown',ended=? WHERE ended IS NULL AND
                   effect IN (SELECT id FROM effects WHERE task=?)""",
                (tx.now, task),
            )
            state = "cancelled" if row["cancel_requested"] else "queued"
            tx.run(
                "UPDATE tasks SET state=?,lease=NULL,updated=?,code='interrupted' WHERE id=?",
                (state, tx.now, task),
            )
            tx.audit(row["scope"], "recovery", task, state)
        return len(expired)

    def claim(self, tx: Tx) -> Work | None:
        self.recover(tx)
        row = tx.one(
            """SELECT t.* FROM tasks t JOIN sessions s ON s.id=t.session
               WHERE t.state IN ('queued','retry_scheduled') AND t.held=0 AND t.due<=?
               AND NOT EXISTS (SELECT 1 FROM tasks a WHERE a.session=t.session AND a.state='running')
               AND NOT EXISTS (SELECT 1 FROM controls c WHERE (c.stopped OR c.draining) AND
                   c.target IN ('*',t.guild,t.guild||':'||t.agent))
               ORDER BY (t.priority+cast((?-t.created)/30 as integer)) DESC,
                 (SELECT count(*) FROM tasks a WHERE a.guild=t.guild AND a.state='running'),
                 s.last_claim, t.created, t.rowid LIMIT 1""",
            (tx.now, tx.now),
        )
        if row is None:
            return None
        scope = Scope.parse(row["scope"])
        task = row["id"]
        gen = row["generation"] + 1
        run = uid()
        attempt = row["attempt"] + 1
        if attempt > self.settings.limits.runs:
            tx.run("UPDATE tasks SET state='blocked',code='run_budget' WHERE id=?", (task,))
            tx.audit(scope.key, "task", task, "run_budget")
            return None
        try:
            self.settings.guild(scope)
            model = self.settings.model("main", scope.agent).name
        except (Blocked, KeyError):
            tx.run("UPDATE tasks SET state='blocked',code='scope_changed' WHERE id=?", (task,))
            return None
        tx.run(
            """UPDATE tasks SET state='running',generation=?,attempt=?,lease=?,updated=?,
               version=version+1 WHERE id=?""",
            (gen, attempt, tx.now + self.settings.limits.lease, tx.now, task),
        )
        tx.run("UPDATE sessions SET last_claim=? WHERE id=?", (tx.now, row["session"]))
        tx.run(
            "INSERT INTO runs(id,task,generation,model,started,state) VALUES(?,?,?,?,?,'running')",
            (run, task, gen, model, tx.now),
        )
        tx.step(run, "perceive", "claimed", task)
        tx.audit(scope.key, "task", task, "running")
        return Work(
            task,
            scope,
            row["kind"],
            row["owner"],
            row["goal"],
            tuple(unpack(row["refs"])),
            run,
            gen,
            tx.controls(scope.guild, scope.agent)[1],
            unpack(row["payload"]),
            attempt,
            unpack(row["checkpoint"]),
        )

    def finish(self, tx: Tx, work: Work, outcome: Outcome) -> Outcome:
        row = tx.one(
            "SELECT * FROM tasks WHERE id=? AND state='running' AND generation=?",
            (work.id, work.generation),
        )
        if not row or row["lease"] <= tx.now:
            return Outcome("blocked", "lease_lost")
        tx.run(
            """UPDATE effects SET state='unknown',code='interrupted',updated=?
               WHERE task=? AND state='dispatching'""",
            (tx.now, work.id),
        )
        tx.run(
            "UPDATE attempts SET ended=?,outcome='unknown' WHERE run=? AND ended IS NULL",
            (tx.now, work.run),
        )
        tx.run(
            """UPDATE effects SET state='confirmed_failed',code='not_admitted',updated=?
               WHERE task=? AND state='prepared'""",
            (tx.now, work.id),
        )
        if row["cancel_requested"]:
            outcome = Outcome("cancelled", "cancelled")
        elif row["held"]:
            outcome = Outcome("blocked", "paused")
        elif outcome.state == "completed" and tx.scalar(
            "SELECT 1 FROM effects WHERE task=? AND state IN ('prepared','dispatching','unknown')",
            (work.id,),
        ):
            outcome = Outcome("blocked", "unsettled_effect")
        elif outcome.code == "new_evidence" or (
            outcome.state == "completed" and tuple(unpack(row["refs"])) != work.refs
        ):
            tx.run(
                """UPDATE turns SET done=1 WHERE task=? AND done=0
                   AND json_type(request,'$.tool_calls') IS NULL""",
                (work.id,),
            )
            outcome = Outcome("retry_scheduled", "new_evidence")
        if outcome.code in {"invalid_resolution", "unverified_claim", "empty_answer"}:
            # A malformed terminal message has no effect to resume. Keep it
            # as evidence, but let a later operator resume re-infer.
            tx.run(
                """UPDATE turns SET done=1 WHERE task=? AND done=0
                   AND json_type(request,'$.tool_calls') IS NULL""",
                (work.id,),
            )
        if outcome.state == "retry_scheduled" and work.attempt >= self.settings.limits.runs:
            outcome = Outcome("blocked", "run_budget")
        tx.run(
            "UPDATE runs SET ended=?,state=?,code=? WHERE id=?",
            (tx.now, outcome.state, outcome.code, work.run),
        )
        tx.run(
            """UPDATE tasks SET state=?,code=?,lease=NULL,due=?,updated=?,version=version+1
               WHERE id=?""",
            (outcome.state, outcome.code, tx.now + outcome.retry_after, tx.now, work.id),
        )
        tx.step(work.run, "reflect", outcome.code, work.id)
        tx.audit(work.scope.key, "task", work.id, outcome.state)
        return outcome

    async def run_one(self) -> Outcome | None:
        from .adapters.rest import WireBudget, budget

        work = await self.store.write(self.claim)
        if work is None:
            return None
        fence = budget.set(WireBudget(self.settings.limits.wire_requests))
        try:
            await self.store.read(lambda tx: guard(tx, work))
            handler = self.handlers.get(work.kind)
            if not handler:
                raise Blocked("missing_handler")
            async with asyncio.timeout(self.settings.limits.seconds):
                result = await handler(work)
            if not isinstance(result, Outcome):
                raise Blocked("no_outcome")
        except Blocked as exc:
            result = Outcome(
                "retry_scheduled" if exc.retry_after else "blocked", exc.code, exc.retry_after
            )
        except TimeoutError:
            result = Outcome("blocked", "time_budget")
        except asyncio.CancelledError:
            # A killed worker is not an operator cancellation. Leave the lease
            # for recovery; the dispatched operation might still have succeeded.
            raise
        except Exception:
            result = Outcome("failed", "handler_error")
        finally:
            budget.reset(fence)
        return await self.store.write(lambda tx: self.finish(tx, work, result))
