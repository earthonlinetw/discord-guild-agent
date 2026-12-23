"""Exercise the same discovery/schema/executor path used by a live Main Agent."""

import json

import pytest

from src.dga.domain import Outcome, pack
from src.dga.queue import enqueue


@pytest.fixture
def layout(config):
    g = config["guilds"]["1"]
    g["channels"]["11"]["operations"] = True
    g["tools"] = [
        "propose_layout",
        "create_channel",
        "create_forum_channel",
        "edit_channel",
        "add_roles_bulk",
    ]
    g["cosmetic_roles"] = ["101"]
    return [
        {
            "key": "age",
            "kind": "forum",
            "name": "restricted",
            "parent": "social",
            "nsfw": True,
            "tags": ["review"],
        },
        {"key": "welcome", "kind": "text", "name": "welcome", "parent": "entry", "nsfw": False},
        {"key": "entry", "kind": "category", "name": "Entry"},
        {"key": "social", "kind": "category", "name": "Social"},
    ]


async def invoke(app, w, name, args, slot="1"):
    call = {"function": {"name": name, "arguments": pack(args)}}
    return await app.catalog.execute(w, call, slot, [name])


async def claim(app, scope, origin="work"):
    await app.store.write(lambda t: enqueue(t, scope, "scheduled", origin, "layout"))
    return await app.store.write(app.queue.claim)


async def test_t30_dependencies_convergence_and_drift(layout, build, scope, discord):
    app = await build()
    w = await claim(app, scope)
    preview = await invoke(app, w, "propose_layout", {"nodes": layout})
    assert preview.ok and not discord.sent
    assert [x["key"] for x in preview.data["diff"]][:2] == ["entry", "social"]
    args = {"nodes": layout, "apply": True}
    result = await invoke(app, w, "propose_layout", args, "2")
    assert result.ok and result.verified
    assert len(discord.sent) == 4
    ids = {i["key"]: i["id"] for i in result.data["items"]}
    channel = discord.channels["1", ids["age"]]
    assert channel["parent_id"] == ids["social"]
    assert channel["nsfw"] and channel["available_tags"] == [{"name": "review"}]
    await app.store.write(lambda t: app.queue.finish(t, w, Outcome("completed", "verified")))
    w = await claim(app, scope, "repeat")
    again = await invoke(app, w, "propose_layout", args)
    assert again.ok and len(discord.sent) == 4
    channel["name"] = "operator edit"
    conflict = await invoke(app, w, "propose_layout", args, "2")
    assert conflict.summary == "layout_conflict" and len(discord.sent) == 4
    assert channel["name"] == "operator edit"


async def test_t41_partial_bulk_never_repeats_verified_child(layout, build, scope, discord):
    app = await build()
    w = await claim(app, scope)
    discord.refused_members.add("5")
    args = {"member_ids": ["4", "5"], "role_id": "101"}
    partial = await invoke(app, w, "add_roles_bulk", args)
    assert partial.status == "partial" and not partial.ok
    discord.refused_members.clear()
    assert (await invoke(app, w, "add_roles_bulk", args)).verified
    assert [a.params["member_id"] for _, a, _ in discord.sent] == ["4", "5"]
    denied = await invoke(app, w, "add_roles_bulk", {**args, "role_id": "999"}, "denied")
    assert denied.summary == "role_not_allowed"


async def test_t41_layout_lost_receipt_recovers_without_repeating_parents(
    layout, build, scope, discord
):
    app = await build()
    w = await claim(app, scope)
    args = {"nodes": layout, "apply": True}
    discord.ambiguous = discord.timeout_after = True
    unknown = await invoke(app, w, "propose_layout", args)
    assert unknown.status == "partial" and len(discord.sent) == 2
    assert [item["status"] for item in unknown.data["items"]].count("dependency_blocked") == 2
    discord.ambiguous = discord.timeout_after = False
    recovered = await invoke(app, w, "propose_layout", args)
    assert recovered.verified and len(discord.sent) == 4
    assert len({op for _, _, op in discord.sent}) == 4


@pytest.mark.parametrize("name", ["create_channel", "create_forum_channel"])
async def test_t19_age_restriction_creation_and_edit(name, layout, config, build, scope, discord):
    config["guilds"]["1"]["managed_channels"] = ["1001"]
    app = await build()
    w = await claim(app, scope)
    result = await invoke(app, w, name, {"name": "discussion", "nsfw": True})
    assert result.data["nsfw"] is True and result.verified
    edited = await invoke(
        app, w, "edit_channel", {"channel_id": result.data["id"], "nsfw": False}, "2"
    )
    assert edited.data["nsfw"] is False
    discord.reject_nsfw = True
    blocked = await invoke(app, w, name, {"name": "other", "nsfw": True}, "3")
    assert blocked.summary == "nsfw_unverifiable"
    assert len(discord.sent) == 2


async def test_layout_dependencies_and_blast_radius(layout, config, build, scope, discord):
    config["limits"]["mutations"] = 2
    app = await build()
    w = await claim(app, scope)
    for nodes, code in (
        (layout, "blast_radius"),
        (layout[:1], "invalid_arguments"),
        ([layout[2], layout[2]], "invalid_arguments"),
    ):
        result = await invoke(app, w, "propose_layout", {"nodes": nodes, "apply": True})
        assert result.summary == code
    assert not discord.sent


async def test_tool_discovery_rechecks_scope(layout, build, scope, discord):
    app = await build()
    w = await claim(app, scope)
    result = await invoke(app, w, "discover_tools", {"group": "channels"})
    assert "propose_layout" in result.data["load"]
    assert "delete_channel" not in result.data["load"]
    denied = await invoke(app, w, "delete_channel", {"channel_id": "999"})
    assert denied.summary == "tool_unavailable"
    assert not discord.sent
    for name, spec in app.catalog.tools.items():
        d = spec.schema()["function"]
        assert d["name"] == name and d["parameters"]["additionalProperties"] is False
        assert "guild_id" not in d["parameters"]["properties"]
        assert json.loads(pack(spec.descriptor()))["version"] >= 1
