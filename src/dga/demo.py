"""An offline, credential-free first governance loop, including an interrupted grant."""

from __future__ import annotations

import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory

from .app import App
from .config import Settings
from .domain import Data, Scope, iso
from .effects import Action, Observation
from .simulation import Clock, Scripted, SimDiscord


def sample(root: Path) -> Settings:
    return Settings.model_validate(
        {
            "database": str(root / "demo.db"),
            "agents": {"Steward": {"prompt": "Evaluate delegated stewardship fairly."}},
            "guilds": {
                "1": {
                    "primary": "Steward",
                    "agents": ["Steward"],
                    "operators": ["99"],
                    "channels": {"11": {"audience": "public", "content": True, "publish": True}},
                    "roles": {
                        "moderator": {
                            "role_id": "17",
                            "eligibility": "Describe a moderation plan.",
                            "permission_ceiling": 0,
                            "review_seconds": 604800,
                        }
                    },
                }
            },
            "models": {"decision": {"name": "scripted-triage"}, "main": {"name": "scripted-main"}},
            "files": {"root": str(root / "files")},
        }
    )


class InterruptedGrant(SimDiscord):
    crashed = False

    async def inspect(self, scope: Scope, action: Action, op: str, receipt: str) -> Observation:
        if receipt and not self.crashed:
            self.crashed = True
            # The remote write already happened. Simulate losing the worker
            # before it can save a response, not an operator cancellation.
            raise asyncio.CancelledError
        return await super().inspect(scope, action, op, receipt)


async def exercise(root: Path) -> Data:
    cfg = sample(root)
    scope = Scope(guild="1", channel="11", agent="Steward")
    clock, remote, provider = Clock(), InterruptedGrant(), Scripted()
    first = App(cfg, remote, provider, clock)
    await first.open(create=True)
    try:
        case = await first.cases.submit(
            scope, "7", "155", "Offer mediation, document exceptions.", "moderator"
        )
        ref = await first.store.read(
            lambda tx: tx.scalar("SELECT ref FROM case_events WHERE case_id=?", (case,))
        )
        provider.answers.extend(
            [
                {"decision": "approve", "reason": "A plan was supplied.", "evidence_refs": [ref]},
                {"decision": "retain", "reason": "Review complete.", "evidence_refs": [ref]},
            ]
        )
        await first.queue.run_one()
        try:
            await first.queue.run_one()
        except asyncio.CancelledError:
            if len(remote.sent) != 1:
                raise
    finally:
        await first.close()
    clock.advance(cfg.limits.lease + 1)
    second = App(cfg, remote, provider, clock)
    await second.open()
    try:
        await second.queue.run_one()
        status = await second.cases.status(scope, "7", case)
        if status["phase"] != "trial" or status["execution"] != "verified":
            raise RuntimeError("grant was not reconciled")
        clock.advance(604800)
        await second.tick()
        reviewed = await second.cases.status(scope, "7", case)
        if reviewed["phase"] != "retained" or len(remote.sent) != 1:
            raise RuntimeError("review or deduplication failed")
        return {
            "mode": "offline scripted simulation",
            "role_dispatches": len(remote.sent),
            "after_restart": status["execution"],
            "first_review_utc": iso(status["review_at"]),
            "after_silent_week": reviewed["phase"],
            "next_review_utc": iso(reviewed["review_at"]),
        }
    finally:
        await second.close()


async def demo() -> Data:
    with TemporaryDirectory(prefix="dga-offline-") as directory:
        return await exercise(Path(directory))
