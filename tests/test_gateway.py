from datetime import UTC, datetime
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock

import pytest

from src.dga.adapters.gateway import AgentClient, Clients, intents_for, recipients
from src.dga.config import Settings
from src.dga.domain import Blocked


def interaction(user=7, channel=11, identifier=101):
    return Obj(
        guild_id=1,
        channel_id=channel,
        user=Obj(id=user),
        id=identifier,
        response=Obj(defer=AsyncMock()),
        edit_original_response=AsyncMock(),
    )


async def test_t29_registered_commands_through_app(config, build):
    g = config["guilds"]["1"]
    g["recovery_channel"] = "111"
    g["roles"] = {"mod": {"role_id": "17", "permission_ceiling": 0, "eligibility": "fixture"}}
    app = await build()
    client = AgentClient(app, "A")
    tree = client.tree
    names = {c.name for c in tree.walk_commands()}
    assert {
        "tasks",
        "logs",
        "agent-status",
        "memory",
        "summary",
        "clear",
        "verbose",
        "stop",
        "resume",
        "max-tool-calling-rounds",
        "apply",
        "withdraw",
        "amend",
        "status",
        "ask",
        "report",
    } <= names
    request = interaction()
    await (
        tree.get_command("admin")
        .get_command("apply")
        .callback(request, "mod", "synthetic evidence")
    )
    request.response.defer.assert_awaited_once_with(ephemeral=True, thinking=True)
    content = request.edit_original_response.await_args.kwargs["content"]
    key = (await app.store.rows("SELECT id FROM cases"))[0]["id"]
    assert key in content and "synthetic evidence" not in content
    other = interaction(user=8)
    await tree.get_command("case").get_command("status").callback(other, key)
    assert key not in other.edit_original_response.await_args.kwargs["content"]
    for user, channel in ((7, 111), (99, 11)):
        await tree.get_command("stop").callback(interaction(user, channel))
        assert not await app.store.rows("SELECT * FROM controls")
    await tree.get_command("stop").callback(interaction(99, 111))
    assert not await app.queue.run_one()
    await tree.get_command("resume").callback(interaction(99, 111))
    assert (await app.store.rows("SELECT stopped FROM controls"))[0]["stopped"] == 0


def test_t29_intents_and_recipient_routing(config):
    for agent, id_ in zip("ABC", ("100", "200", "300"), strict=True):
        config["agents"][agent] = {"bot_id": id_}
    cfg = Settings.model_validate(config)
    assert recipients(cfg, "1", [], None) == (["A"], False)
    assert recipients(cfg, "1", ["300", "200"], None) == (["B", "C"], True)
    assert recipients(cfg, "1", [], "300") == (["C"], True)
    assert intents_for(cfg, "A").message_content
    assert not intents_for(cfg, "A").presences


async def test_t33_t34_gateway_ignores_unconfigured_channels_and_suppresses_bots(
    config, build, monkeypatch
):
    config["agents"]["A"]["bot_id"] = "100"
    app = await build()
    client = AgentClient(app, "A")
    # Simulate the ready/authenticated gateway, not a connection or sync.
    monkeypatch.setattr(client, "accepts", lambda gid: gid == "1")
    msg = Obj(
        guild=Obj(id=1),
        channel=Obj(id=55),
        author=Obj(bot=False, id=7),
        webhook_id=None,
        reference=None,
        mentions=[Obj(id=100)],
        embeds=[],
        attachments=[],
        created_at=datetime.now(UTC),
        id=52,
        content="hello",
    )
    await client.on_message(msg)
    assert not await app.store.rows("SELECT * FROM events")
    msg.channel.id = 11
    await client.on_message(msg)
    msg.author.bot = True
    msg.id = 53
    await client.on_message(msg)
    assert len(await app.store.rows("SELECT id FROM tasks")) == 1
    feedback = await app.store.rows("SELECT excerpt FROM deliveries WHERE purpose='feedback'")
    assert feedback == [{"excerpt": ""}]
    await client.on_raw_message_delete(Obj(guild_id=1, channel_id=11, message_id=52))
    assert (await app.queue.run_one()).code == "evidence_revoked"


async def test_t39_shadow_registration_impossible(config, build):
    config["deployment"] = "shadow"
    app = await build()
    with pytest.raises(Blocked):
        await Clients().request_sync(app)
    assert not await app.store.rows("SELECT id FROM tasks")
