"""Private interaction protocol; no Discord token is stored in work payloads."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Protocol

from .domain import Blocked, Event, Scope
from .journal import record
from .queue import Queue, enqueue
from .store import Tx


class Interaction(Protocol):
    async def defer_private(self) -> None: ...
    async def finish_private(self, text: str) -> None: ...


class Interactions:
    def __init__(self, queue: Queue):
        self.queue = queue

    async def handle(self, interaction: Interaction, submit: Callable[[], Awaitable[str]]) -> None:
        """Protocol acknowledgement, then acceptance only on successful commit."""
        await interaction.defer_private()
        try:
            text = await submit()
        except Exception:
            text = "無法確認受理，請私下查詢狀態。"
        await interaction.finish_private(text)

    async def petition(
        self, scope: Scope, actor: str, interaction_id: str, body: str, *, notify: bool = False
    ) -> str:
        policy = self.queue.settings.guild(scope)
        if notify and "send_dm" not in policy.tools:
            raise Blocked("notification_disabled")
        private = Scope(
            guild=scope.guild, channel=scope.channel, agent=scope.agent, case=interaction_id
        )
        if not body.strip():
            raise Blocked("empty_request")

        def submit(tx: Tx) -> str:
            event = Event(
                scope=private,
                actor=actor,
                kind="petition.submitted",
                at=tx.now,
                source="interaction",
                source_key=interaction_id,
                text=body,
            )
            ref, _ = record(tx, event, "petition", body=body, available=tx.now)
            return enqueue(
                tx,
                private,
                "petition",
                "petition:" + ref,
                "Address this private petition.",
                [ref],
                owner=actor,
                priority=15,
                payload={"notify": notify},
            )

        return await self.queue.store.write(submit)

    async def status(self, scope: Scope, actor: str, task_id: str) -> str:
        self.queue.settings.guild(scope)

        def read(tx: Tx) -> str:
            task = tx.require(
                """SELECT t.scope,t.state,t.code,t.held,t.cancel_requested,a.content
                   FROM tasks t LEFT JOIN answers a ON t.id=a.task
                   WHERE t.id=? AND t.owner=? AND t.guild=? AND t.agent=?""",
                (task_id, actor, scope.guild, scope.agent),
            )
            if Scope.parse(task["scope"]).channel != scope.channel or not actor:
                raise Blocked("not_found")
            if task["state"] == "running" and task["cancel_requested"]:
                return "cancel_requested"
            if task["held"]:
                return "paused"
            return f"{task['state']} {task['code']}\n{task['content'] or ''}".strip()

        return await self.queue.store.read(read)
