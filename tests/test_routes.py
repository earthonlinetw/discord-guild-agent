"""Discord domain contracts below the registry, without real requests or bot credentials.

These assert the supported subset and its preconditions, not platform acceptance.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.dga.adapters.channels import channel_check, channel_request
from src.dga.adapters.permissions import Authority
from src.dga.adapters.reads import invite_ref, query
from src.dga.adapters.routes import guild_changes, members, messages
from src.dga.config import Settings
from src.dga.domain import Blocked
from src.dga.effects import Action


@pytest.fixture
def auth(config, scope):
    cfg = config["guilds"]["1"]
    cfg["managed_channels"] = ["11", "12", "13"]
    cfg["cosmetic_roles"] = ["4", "5"]
    cfg["roles"] = {"mod": {"role_id": "6", "eligibility": "plan", "permission_ceiling": 0}}
    cfg["protected_roles"] = ["7"]
    config["agents"]["A"] = {"bot_id": "9"}
    policy = Settings.model_validate(config).guild(scope)
    roles = {
        k: {
            "id": k,
            "name": "test" + k,
            "permissions": "8" if k == "8" else "0",
            "position": int(k),
        }
        for k in ("1", "4", "5", "6", "7", "8")
    }
    channels = {
        k: {"id": k, "type": 0, "guild_id": "1", "name": "room" + k, "nsfw": False}
        for k in policy.managed_channels
    }
    channels["13"]["type"] = 4
    return Authority(scope, policy, "9", "99", roles, {"8"}, channels, {"id": "1", "name": "test"})


def arguments(app, name, args):
    return app.catalog.tools[name].args.model_validate(args).model_dump(exclude_none=True)


@pytest.mark.parametrize(
    ("kind", "payload", "method", "tail"),
    [
        ("create_channel", {"name": "topic", "nsfw": True}, "POST", "/guilds/1/channels"),
        ("create_category", {"name": "category"}, "POST", "/guilds/1/channels"),
        (
            "create_stage_channel",
            {"name": "stage", "category_id": "13"},
            "POST",
            "/guilds/1/channels",
        ),
        ("create_voice_channel", {"name": "voice"}, "POST", "/guilds/1/channels"),
        (
            "create_forum_channel",
            {"name": "forum", "nsfw": True, "tags": ["one"]},
            "POST",
            "/guilds/1/channels",
        ),
        ("edit_channel", {"channel_id": "11", "nsfw": True}, "PATCH", "/channels/11"),
        ("edit_channel_position", {"channel_id": "11", "position": 4}, "PATCH", "/channels/11"),
        ("set_channel_slowmode", {"delay": 60}, "PATCH", "/channels/11"),
        ("delete_channel", {"channel_id": "11"}, "DELETE", "/channels/11"),
    ],
)
def test_channel_mutation_and_readback(app, auth, kind, payload, method, tail):
    action = Action(kind, "11", arguments(app, kind, payload))
    assert not channel_check(auth, action, "").satisfied
    verb, path, data = channel_request(auth, action)
    assert (verb, path) == (method, tail)
    if verb == "DELETE":
        del auth.channels["11"]
    elif verb == "PATCH":
        auth.channels["11"].update(data)
    else:
        auth.channels["11"] = {"id": "11", "guild_id": "1", **data}
    assert channel_check(auth, action, "11").satisfied


@pytest.mark.parametrize(
    ("kind", "payload", "method", "suffix"),
    [
        ("pin_message", {}, "PUT", "/messages/pins/55"),
        ("unpin_message", {}, "DELETE", "/messages/pins/55"),
        ("delete_message", {}, "DELETE", "/messages/55"),
        ("edit_message", {"content": "updated"}, "PATCH", "/messages/55"),
        ("add_reaction", {"emoji": "x"}, "PUT", "/messages/55/reactions/x/@me"),
        ("create_thread", {"name": "test"}, "POST", "/messages/55/threads"),
        ("crosspost_message", {}, "POST", "/messages/55/crosspost"),
    ],
)
async def test_message_contract(app, auth, kind, payload, method, suffix):
    if kind == "crosspost_message":
        auth.channels["11"]["type"] = 5
    msg = {
        "id": "55",
        "channel_id": "11",
        "author": {"id": "9"},
        "content": "old",
        "pinned": kind == "unpin_message",
    }
    api = SimpleNamespace(get=AsyncMock(return_value=msg))
    action = Action(kind, "11", arguments(app, kind, {"message_id": "55", **payload}))
    state, (verb, path, body) = await messages(api, auth, action, "op", "")
    assert not state.satisfied and (verb, path) == (method, "/channels/11" + suffix)
    if kind == "edit_message":
        assert body["allowed_mentions"]["parse"] == []
        msg["content"] = "updated"
    if kind == "delete_message":
        api.get.return_value = None
    msg.update(
        pinned=kind == "pin_message",
        flags=1,
        reactions=[{"me": True, "emoji": {"name": "x"}}],
        thread={"name": "test", "id": "55"},
    )
    assert (await messages(api, auth, action, "op", "ack"))[0].satisfied


@pytest.mark.parametrize(
    ("kind", "params"),
    [
        ("edit_thread", {"name": "new"}),
        ("archive_thread", {}),
        ("unarchive_thread", {}),
        ("create_forum_post", {"title": "idea", "content": "description", "tag_ids": ["44"]}),
    ],
)
async def test_thread_contract(app, auth, kind, params):
    post = kind == "create_forum_post"
    auth.channels["11"].update(
        type=15 if post else 11, thread_metadata={"archived": kind == "unarchive_thread"}
    )
    action = Action(kind, "11", arguments(app, kind, params))
    api = SimpleNamespace(
        get=AsyncMock(
            side_effect=[
                {"parent_id": "11", "guild_id": "1", "name": "idea"},
                {"author": {"id": "9"}, "content": "description"},
            ]
        )
    )
    state, (verb, path, body) = await messages(api, auth, action, "op", "")
    assert not state.satisfied
    if post:
        assert verb == "POST" and body["applied_tags"] == ["44"]
        assert body["message"]["allowed_mentions"]["parse"] == []
    else:
        assert verb == "PATCH" and path == "/channels/11"
        auth.channels["11"]["thread_metadata"].update(body)
    assert (await messages(api, auth, action, "op", "44"))[0].satisfied


@pytest.mark.parametrize(
    ("kind", "params", "method"),
    [
        ("assign_role", {"role_id": "4"}, "PUT"),
        ("remove_role", {"role_id": "4"}, "DELETE"),
        ("kick_member", {}, "DELETE"),
        ("ban_member", {}, "PUT"),
        ("unban_member", {}, "DELETE"),
        ("change_nickname", {"nickname": "new"}, "PATCH"),
        ("timeout_member", {"duration_seconds": 30}, "PATCH"),
        ("remove_timeout", {}, "PATCH"),
        ("mute_member", {}, "PATCH"),
        ("unmute_member", {}, "PATCH"),
        ("move_member", {"channel_id": "12"}, "PATCH"),
    ],
)
async def test_member_contract(app, auth, kind, params, method):
    key = "user_id" if kind == "unban_member" else "member_id"
    args = arguments(app, kind, {key: "12", **params})
    if kind == "timeout_member":
        args["until"] = "2030-01-01T00:00:00Z"
    action = Action(kind, "member:12", args)
    member = {
        "user": {"id": "12"},
        "roles": ["4"] if kind == "remove_role" else [],
        "communication_disabled_until": "2030-01-02T00:00:00Z"
        if kind == "remove_timeout"
        else None,
    }
    changed = False

    async def get(s, path, **kw):
        if "/bans/" in path:
            return {"user": {"id": "12"}} if changed == (kind == "ban_member") else None
        if "/voice-states/" in path:
            return {
                "channel_id": "12" if changed else "11",
                "mute": changed == (kind == "mute_member"),
            }
        if kind == "kick_member" and changed:
            return None
        return member

    api = SimpleNamespace(get=get)
    state, (verb, path, body) = await members(api, auth, action, "op", "")
    assert not state.satisfied and verb == method and path.startswith("/guilds/1/")
    changed = True
    if kind in {"assign_role", "remove_role"}:
        member["roles"] = ["4"] if kind == "assign_role" else []
    elif body:
        member.update(body)
    assert (await members(api, auth, action, "op", "ack"))[0].satisfied


@pytest.mark.parametrize(
    ("kind", "params", "method"),
    [
        ("edit_guild", {"name": "new"}, "PATCH"),
        ("create_role", {"name": "colour"}, "POST"),
        ("edit_role", {"name": "colour", "role_id": "4"}, "PATCH"),
        ("delete_role", {"role_id": "4"}, "DELETE"),
        ("set_channel_permissions", {"channel_id": "11", "deny": ["send_messages"]}, "PUT"),
        ("edit_role_position", {"role_id": "4", "position": 5}, "PATCH"),
        ("create_webhook", {"name": "hook"}, "POST"),
        ("delete_webhook", {"resource_id": "15"}, "DELETE"),
        ("create_invite", {}, "POST"),
        ("delete_invite", {"invite_ref": invite_ref("synthetic")}, "DELETE"),
        ("create_automod_rule", {"name": "block", "keywords": ["keyword"]}, "POST"),
        (
            "edit_automod_rule",
            {"resource_id": "15", "name": "block", "keywords": ["keyword"]},
            "PATCH",
        ),
        ("delete_automod_rule", {"resource_id": "15"}, "DELETE"),
        (
            "create_scheduled_event",
            {
                "name": "test",
                "start_time": "2030-01-01T00:00:00Z",
                "end_time": "2030-01-02T00:00:00Z",
                "location": "online",
            },
            "POST",
        ),
        ("delete_emoji", {"resource_id": "15"}, "DELETE"),
        ("delete_sticker", {"resource_id": "15"}, "DELETE"),
        ("delete_scheduled_event", {"resource_id": "15"}, "DELETE"),
    ],
)
async def test_guild_route_and_readback(app, auth, kind, params, method):
    action = Action(kind, "11", arguments(app, kind, params))
    changed = False

    async def get(s, path, **kw):
        if "webhooks" in path:
            return (
                [{"id": "15", "name": "hook", "user": {"id": "9"}}]
                if changed == (kind == "create_webhook")
                else []
            )
        if "invites" in path:
            return (
                [{"code": "synthetic", "inviter": {"id": "9"}}]
                if changed == (kind == "create_invite")
                else []
            )
        if changed and method == "DELETE":
            return None
        if "auto-moderation" in path:
            return {
                "creator_id": "9",
                "trigger_type": 1,
                "name": "block" if changed else "old",
                "trigger_metadata": {"keyword_filter": ["keyword"]},
                "enabled": True,
            }
        if "scheduled-events" in path:
            return {"name": "test", "scheduled_start_time": "2030-01-01T00:00:00Z"}
        return {"id": "15"}

    api = SimpleNamespace(get=get)
    state, (verb, path, body) = await guild_changes(api, auth, action, "op", "")
    assert not state.satisfied and verb == method and path.startswith("/")
    if kind == "create_role":
        auth.roles["15"] = {**body, "id": "15", "position": 2}
    elif kind == "edit_role":
        auth.roles["4"].update(body)
    elif kind == "delete_role":
        del auth.roles["4"]
    elif kind == "set_channel_permissions":
        auth.channels["11"]["permission_overwrites"] = [{**body, "id": "1"}]
    elif kind == "edit_role_position":
        auth.roles["4"]["position"] = body[0]["position"]
    elif kind == "edit_guild":
        auth.server.update(body)
    changed = True
    receipt = invite_ref("synthetic") if kind == "create_invite" else "15"
    assert (await guild_changes(api, auth, action, "op", receipt))[0].satisfied


@pytest.mark.parametrize(
    "kind",
    [
        "get_server_info",
        "get_channel_info",
        "list_categories",
        "permission_audit",
        "list_permissions",
        "list_roles",
        "get_message",
        "get_channel_history",
        "get_pinned_messages",
        "read_image",
        "search_messages",
        "get_member_info",
        "list_members",
        "get_audit_log",
        "list_active_threads",
        "list_invites",
        "list_bans",
        "prune_members_preview",
        "list_emojis",
        "list_available_emojis",
        "list_stickers",
        "list_webhooks",
        "list_automod_rules",
        "list_scheduled_events",
    ],
)
async def test_read_projection_excludes_unknown_fields(kind, app, auth, monkeypatch):
    monkeypatch.setattr(Authority, "fetch", AsyncMock(return_value=auth))
    row = {
        "id": "22",
        "content": "content",
        "author": {"id": "10"},
        "user": {"id": "12"},
        "code": "synthetic",
        "name": "test",
        "parent_id": "11",
        "type": 11,
        "token": "FORBIDDEN_SENTINEL",
    }

    async def get(s, path, *a, **kw):
        if path.endswith("/messages/pins"):
            return {"items": [{"message": row}]}
        if path.endswith("/audit-logs"):
            return {"audit_log_entries": [row]}
        if path.endswith("/threads/active"):
            return {"threads": [row]}
        if kind in {"get_message", "read_image", "get_member_info", "prune_members_preview"}:
            return row
        return [row]

    api = SimpleNamespace(settings=app.settings, get=get)
    spec = app.catalog.tools[kind].args
    args = spec.model_validate(
        {
            k: ("content" if k == "query" else "22")
            for k, f in spec.model_fields.items()
            if f.is_required()
        }
    ).model_dump()
    result = await query(api, auth.s, kind, args)
    assert isinstance(result, dict) and "FORBIDDEN_SENTINEL" not in str(result)


async def test_hierarchy_crossing_denied(auth):
    api = SimpleNamespace()
    for action in (
        Action("edit_role_position", "role:4", {"role_id": "4", "position": 7}),
        Action("delete_role", "role:6", {"role_id": "6"}),
    ):
        with pytest.raises(Blocked):
            await guild_changes(api, auth, action, "op", "")
