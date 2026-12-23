"""No user/recipient or notification body is selectable by a model."""

from ..domain import Blocked, Data, Outcome, Result, Work, unpack
from ..effects import Action
from ..queue import guard
from ..runtime import Runtime
from ..store import Tx
from .catalog import Empty, Spec


class Notices:
    def __init__(self, runtime: Runtime):
        self.runtime = runtime
        runtime.queue.handlers["notify"] = self.notify
        runtime.catalog.add(
            Spec(
                "send_dm",
                "receipts",
                "Only a one-time, explicitly requested private status notice.",
                Empty,
                self.send,
                "publish",
            )
        )

    async def notify(self, w: Work) -> Outcome:
        result = await self.send(w, {}, "notice")
        if result.verified:
            return Outcome("completed", "delivered")
        return Outcome(
            "retry_scheduled" if result.retry_after else "blocked",
            result.summary,
            result.retry_after,
        )

    async def send(self, w: Work, a: Data, slot: str) -> Result:
        def consent(t: Tx) -> None:
            row = guard(t, w)
            if w.kind != "notify" or not w.scope.case:
                raise Blocked("consent_required")
            parent = t.require(
                """SELECT t.payload,t.created FROM tasks t JOIN answers a ON a.task=t.id
                   WHERE t.id=? AND t.kind='petition' AND t.scope=? AND t.owner=? AND NOT t.cancel_requested""",
                (row["parent"], w.scope.key, w.owner),
            )
            if not unpack(parent["payload"]).get("notify") or t.now >= parent["created"] + 3600:
                raise Blocked("consent_required")

        await self.runtime.store.read(consent)
        dm = await self.runtime.effects.perform(
            w,
            "receipt-channel",
            Action("open_dm", "dm:" + w.owner, {"recipient": w.owner}),
            validate=consent,
        )
        if not dm.verified or not dm.data.get("id"):
            return dm
        return await self.runtime.effects.perform(
            w,
            "receipt-body",
            Action("send_dm", "dm:" + w.owner, {"recipient": w.owner, "channel": dm.data["id"]}),
            validate=consent,
        )
