"""Reproducible scheduling experiment, using the real journal/claims and synthetic time."""

from __future__ import annotations

import math
import time
from pathlib import Path
from tempfile import TemporaryDirectory

from .app import App
from .config import Model, Settings
from .context import Request
from .demo import sample
from .domain import Data, Event, Role, Scope, pack, unpack
from .providers import Reply
from .simulation import Clock, SimDiscord


class ObserveOnly:
    external = False

    async def complete(self, role: Role, model: Model, request: Request) -> Reply:
        if role != "decision" or request.tools:
            raise AssertionError("only triage is expected on this fixture")
        payload = unpack(request.payload()["messages"][-1]["content"])["data"]
        return Reply(
            pack(
                {
                    "schema_version": 1,
                    "decision": "OBSERVE",
                    "priority": "normal",
                    "scope": {"guild_id": request.scope.guild, "channel_id": request.scope.channel},
                    "target_agent": request.scope.agent,
                    "event_ids": [x["event"] for x in payload["events"]],
                    "reason": "synthetic ordinary batch",
                }
            ),
            reported_model="scripted-triage",
        )


async def replay(slots: int = 4, *, merge: bool = True) -> Data:
    if not 1 <= slots <= 16:
        raise ValueError("invalid slots")
    with TemporaryDirectory(prefix="dga-replay-") as temp:
        raw = sample(Path(temp)).model_dump()
        raw["limits"].update(coalesce=0.0, batch=50 if merge else 1, max_age=5.0, backlog=500)
        raw["guilds"]["1"]["channels"] = {str(i): {"content": True} for i in range(11, 23)}
        cfg = Settings.model_validate(raw)
        clock = Clock()
        transport = SimDiscord()
        app = App(cfg, transport, ObserveOnly(), clock)
        await app.open(create=True)
        start = time.perf_counter()
        try:
            pending = None
            tick = 0
            while tick < 600:
                if tick < 60 and tick % 2 == 0:
                    for cid in cfg.guilds["1"].channels:
                        await app.journal.accept(
                            Event(
                                scope=Scope(guild="1", channel=cid, agent="Steward"),
                                at=clock(),
                                actor="7",
                                kind="message.created",
                                source_key=f"{tick}:{cid}",
                                text="synthetic",
                            )
                        )
                # One simulated second per provider slot. This measures the
                # wait from eligibility to claim, not real provider latency.
                worked = 0
                for _ in range(slots):
                    if not await app.attention.run_one():
                        break
                    worked += 1
                if not worked and tick >= 60:
                    break
                tick += 1
                clock.advance(1)
                if tick == 60:
                    pending = await app.store.read(
                        lambda t: t.scalar("SELECT count(*) FROM deliveries WHERE state='pending'")
                    )
            rows = await app.store.rows(
                """SELECT e.id,d.id AS batch,d.created-e.received AS delay
                   FROM decisions d JOIN json_each(d.refs) r JOIN events e ON r.value=e.id
                   WHERE d.code='validated' ORDER BY delay"""
            )
            if len(rows) != 360 or len({r["id"] for r in rows}) != 360 or transport.sent:
                raise RuntimeError("replay coverage failed")
            return {
                "mode": "synthetic timing; scripted OBSERVE",
                "merge_pending": merge,
                "slots": slots,
                "events": len(rows),
                "calls": len({r["batch"] for r in rows}),
                "pending_60s": pending,
                "p95_wait_seconds": rows[math.ceil(0.95 * len(rows)) - 1]["delay"],
                "max_wait_seconds": rows[-1]["delay"],
                "drain_second": tick,
                "host_runtime_seconds": round(time.perf_counter() - start, 3),
            }
        finally:
            await app.close()
