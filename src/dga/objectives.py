"""Explicit owner objectives only. Missed intervals coalesce; never manufacture activity."""

from __future__ import annotations

import hashlib

from .config import Objective, Settings
from .domain import Event, Scope, instant
from .journal import Journal
from .queue import enqueue
from .scheduler import Scheduler
from .store import Tx


class Objectives:
    def __init__(self, settings: Settings, scheduler: Scheduler, journal: Journal):
        self.settings = settings
        scheduler.maintenance.append(self.check)
        journal.listeners.append(self.observe)

    def check(self, t: Tx) -> None:
        for gid, g in self.settings.guilds.items():
            for obj in g.objectives:
                if obj.event is None:
                    self.consider(t, Scope(guild=gid, channel=obj.channel_id, agent=g.primary), obj)

    def observe(self, t: Tx, event: Event, ref: str) -> None:
        scope = event.scope
        g = self.settings.guild(scope)
        if event.own or event.direct or scope.agent != g.primary:
            return
        for obj in g.objectives:
            if (
                obj.event == event.kind
                and obj.channel_id == scope.channel
                and self.consider(t, scope, obj, ref)
            ):
                t.run(
                    "UPDATE deliveries SET state='covered' WHERE scope=? AND event=?",
                    (scope.key, ref),
                )

    def consider(self, t: Tx, s: Scope, obj: Objective, ref: str | None = None) -> bool:
        expires = instant(obj.expires_at)
        if expires <= t.now or t.controls(s.guild, s.agent)[0]:
            return False
        revision = hashlib.sha256(obj.model_dump_json().encode()).hexdigest()
        args = (s.guild, obj.key, revision)
        t.run("INSERT OR IGNORE INTO objectives VALUES(?,?,?,?,0,NULL)", (*args, t.now))
        row = t.require("SELECT * FROM objectives WHERE guild=? AND name=? AND revision=?", args)
        if row["count"] >= obj.occurrences or row["next_at"] > t.now:
            return False
        if row["last_task"] and t.scalar(
            "SELECT 1 FROM tasks WHERE id=? AND state NOT IN ('completed','failed','cancelled')",
            (row["last_task"],),
        ):
            return False
        task = enqueue(
            t,
            s,
            "objective",
            f"objective:{s.guild}:{revision}:{row['count']}",
            obj.purpose,
            [ref] if ref else [],
            priority=0,
            deadline=expires,
            payload={"objective": obj.key, "revision": revision},
        )
        t.run(
            """UPDATE objectives SET next_at=?,count=count+1,last_task=?
               WHERE guild=? AND name=? AND revision=?""",
            (t.now + obj.every_seconds, task, *args),
        )
        t.audit(s.key, "objective", task, "due")
        return True
