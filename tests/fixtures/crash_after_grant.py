"""Child process of test_process_recovery.py. Never import a live configuration."""

import asyncio
import json
import os
import sys
from pathlib import Path

from src.dga.app import App
from src.dga.demo import sample
from src.dga.domain import Scope
from src.dga.simulation import Clock, Scripted, SimDiscord


async def interrupt(root):
    class Remote(SimDiscord):
        async def dispatch(self, scope, action, op):
            await super().dispatch(scope, action, op)
            with (root / "fake-remote.json").open("x", encoding="utf8") as out:
                json.dump([list(k) + [v] for k, v in self.memberships.items()], out)
                out.flush()
                os.fsync(out.fileno())
            os._exit(93)  # no cleanup, no local acknowledgement

    assert not (root / "demo.db").exists()
    provider = Scripted()
    app = App(sample(root), Remote(), provider, Clock())
    await app.open(create=True)
    s = Scope(guild="1", channel="11", agent="Steward")
    await app.cases.submit(s, "7", "1", "trial statement", "moderator")
    ref = await app.store.read(lambda t: t.scalar("SELECT ref FROM case_events"))
    provider.answers.append({"decision": "approve", "reason": "fixture", "evidence_refs": [ref]})
    assert (await app.queue.run_one()).code == "approved"
    await app.queue.run_one()
    raise AssertionError("did not reach the simulated remote effect")


if __name__ == "__main__":
    asyncio.run(interrupt(Path(sys.argv[1])))
