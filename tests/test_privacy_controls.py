from types import SimpleNamespace as Obj

import pytest

from src.dga.adapters.gateway import AgentClient
from src.dga.domain import Blocked


async def test_unrelated_channel_and_feedback_do_not_become_prompts(config, build, monkeypatch):
    config["guilds"]["1"]["channels"]["11"]["events"] = ["message.created", "message.edited"]
    app = await build()
    client = AgentClient(app, "A")
    monkeypatch.setattr(client, "accepts", lambda guild: guild == "1")
    await client._change(Obj(id=1), "channel.updated", 555, {"overwrites": {"777": [0, 8]}})
    assert not await app.store.rows("SELECT * FROM world")
    await client.on_raw_message_edit(
        Obj(
            guild_id=1,
            channel_id=11,
            message_id=88,
            data={
                "author": {"bot": True},
                "content": "synthetic outbound edit",
            },
        )
    )
    assert await app.store.rows("SELECT purpose,excerpt FROM deliveries") == [
        {"purpose": "feedback", "excerpt": ""}
    ]


async def test_draining_accepts_inflight_but_not_new_claims(app, scope, direct):
    from src.dga.queue import enqueue, guard

    await app.journal.accept(direct)
    active = await app.store.write(app.queue.claim)
    await app.queue.drain("1")
    await app.store.write(
        lambda t: enqueue(
            t, scope.model_copy(update={"channel": "12"}), "scheduled", "second", "test"
        )
    )
    assert await app.store.read(lambda t: guard(t, active))
    assert not await app.queue.run_one()
    await app.queue.control("1", True)
    await app.queue.control("1", False)
    with pytest.raises(Blocked, match="stopped"):
        await app.store.read(lambda t: guard(t, active))
