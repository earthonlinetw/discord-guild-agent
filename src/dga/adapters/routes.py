"""Bot-only REST plans and independent, resource-specific postconditions."""

from __future__ import annotations

from urllib.parse import quote

from ..domain import Blocked, Data, instant
from ..effects import Action, Observation
from .permissions import Authority, flags
from .reads import invite_ref
from .rest import DiscordHTTP

type Route = tuple[str, str, Data | list[Data] | None]
type Evaluation = tuple[Observation, Route | None]


async def messages(
    api: DiscordHTTP, auth: Authority, a: Action, op: str, receipt: str
) -> Evaluation:
    s, p, name = auth.s, a.params, a.kind
    channel = auth.channels[s.channel]
    thread = channel["type"] in {10, 11, 12}
    c = f"/channels/{s.channel}"
    base = c + "/messages"
    silent = {"parse": [], "replied_user": False}
    if name in {"send_message", "reply_message"}:
        auth.require("send_messages_in_threads" if thread else "send_messages", s.channel)
        auth.require("read_message_history", s.channel)
        rows: list[Data] = []
        if receipt == "lookup":
            rows = await api.get(s, base, {"limit": 25})
        elif receipt:
            rows = [await api.get(s, base + "/" + receipt)]
        for row in rows:
            if (
                row["author"]["id"] == auth.bot
                and row["channel_id"] == s.channel
                and row["content"] == p["content"]
                and (row["id"] == receipt or str(row.get("nonce")) == op[:25])
            ):
                return Observation(True, True, {"id": row["id"]}), None
        body: Data = {
            "content": p["content"],
            "allowed_mentions": silent,
            "nonce": op[:25],
            "enforce_nonce": True,
        }
        if name == "reply_message":
            body["message_reference"] = {
                "message_id": p["message_id"],
                "channel_id": s.channel,
                "fail_if_not_exists": True,
            }
        return Observation(), ("POST", base, body)
    if name in {"archive_thread", "unarchive_thread", "edit_thread"}:
        if not thread:
            raise Blocked("not_thread")
        auth.require("manage_threads", s.channel)
        meta = channel["thread_metadata"]
        body = (
            {"archived": name == "archive_thread"}
            if name != "edit_thread"
            else {("rate_limit_per_user" if k == "slowmode_delay" else k): v for k, v in p.items()}
        )
        if not body:
            raise Blocked("empty_edit")
        current = {**channel, **meta}
        return Observation(
            all(current.get(k) == v for k, v in body.items()), bool(receipt), {"id": s.channel}
        ), ("PATCH", c, body)
    if name == "create_forum_post":
        if channel["type"] != 15:
            raise Blocked("not_forum")
        auth.require("send_messages", s.channel)
        if receipt:
            created = await api.get(s, "/channels/" + receipt)
            if (
                created.get("parent_id") != s.channel
                or created.get("guild_id") != s.guild
                or created.get("name") != p["title"]
            ):
                raise Blocked("thread_mismatch")
            starter = await api.get(s, f"/channels/{receipt}/messages/{receipt}")
            ok = starter["author"]["id"] == auth.bot and starter["content"] == p["content"]
            return Observation(ok, ok, {"id": receipt}), None
        return Observation(), (
            "POST",
            c + "/threads",
            {
                "name": p["title"],
                "message": {"content": p["content"], "allowed_mentions": silent},
                "applied_tags": p["tag_ids"],
            },
        )
    auth.require("read_message_history", s.channel)
    path = base + "/" + p["message_id"]
    delete = name in {"delete_message", "bulk_delete_messages"}
    msg = await api.get(s, path, missing=delete)
    if msg is None:
        return Observation(True, bool(receipt), {"id": p["message_id"]}), None
    if msg.get("channel_id") != s.channel:
        raise Blocked("channel_scope")
    fields = {"id": msg["id"]}
    if delete:
        auth.require("manage_messages", s.channel)
        if msg["author"]["id"] in {*auth.policy.operators, auth.owner}:
            raise Blocked("protected_identity")
        return Observation(False, False, fields), ("DELETE", path, None)
    if name == "edit_message":
        if msg["author"]["id"] != auth.bot:
            raise Blocked("not_author")
        return Observation(msg["content"] == p["content"], bool(receipt), fields), (
            "PATCH",
            path,
            {"content": p["content"], "allowed_mentions": silent},
        )
    if name in {"pin_message", "unpin_message"}:
        auth.require("pin_messages", s.channel)
        pin = name == "pin_message"
        return Observation(bool(msg.get("pinned")) == pin, bool(receipt), fields), (
            "PUT" if pin else "DELETE",
            c + "/messages/pins/" + p["message_id"],
            None,
        )
    if name == "add_reaction":
        auth.require("add_reactions", s.channel)
        ok = any(
            x["me"]
            and (
                x["emoji"].get("name") == p["emoji"]
                or f"{x['emoji']['name']}:{x['emoji']['id']}" == p["emoji"]
            )
            for x in msg.get("reactions", [])
        )
        return Observation(ok, bool(receipt), fields), (
            "PUT",
            path + "/reactions/" + quote(p["emoji"], safe="") + "/@me",
            None,
        )
    if name == "create_thread":
        auth.require("create_public_threads", s.channel)
        existing = msg.get("thread")
        if existing and existing["name"] != p["name"]:
            raise Blocked("thread_exists")
        return Observation(
            bool(existing), bool(receipt), {"id": existing["id"]} if existing else {}
        ), (
            "POST",
            path + "/threads",
            {"name": p["name"], "auto_archive_duration": p["auto_archive_duration"]},
        )
    if name == "crosspost_message":
        if (
            channel["type"] != 5
            or msg["author"]["id"] != auth.bot
            or auth.policy.channels[s.channel].audience != "public"
        ):
            raise Blocked("crosspost_denied")
        auth.require("send_messages", s.channel)
        return Observation(bool(msg.get("flags", 0) & 1), bool(receipt), fields), (
            "POST",
            path + "/crosspost",
            None,
        )
    raise Blocked("unsupported_operation")


async def members(
    api: DiscordHTTP, auth: Authority, a: Action, op: str, receipt: str
) -> Evaluation:
    s, p, name = auth.s, a.params, a.kind
    target = p.get("member_id") or p["user_id"]
    base = f"/guilds/{s.guild}"
    member_path = base + "/members/" + target
    if target in {*auth.policy.operators, auth.bot, auth.owner}:
        raise Blocked("protected_identity")
    if name in {"ban_member", "unban_member"}:
        auth.require("ban_members")
        ban_path = base + "/bans/" + target
        ban = await api.get(s, ban_path, missing=True)
        if name == "unban_member":
            return Observation(ban is None, bool(receipt), {"member_id": target}), (
                "DELETE",
                ban_path,
                None,
            )
        if ban is not None:
            return Observation(True, bool(receipt), {"member_id": target}), None
    member = await api.get(s, member_path, missing=name == "kick_member")
    if member is None:
        return Observation(True, bool(receipt), {"member_id": target}), None
    auth.member(member, target)
    if name == "ban_member":
        return Observation(), ("PUT", ban_path, {"delete_message_seconds": 0})
    if name == "kick_member":
        auth.require("kick_members")
        return Observation(), ("DELETE", member_path, None)
    if name in {"assign_role", "remove_role", "case_role", "add_roles_bulk"}:
        rid = p["role_id"]
        role = auth.role(rid)
        want = p.get("present", name != "remove_role")
        roles = set(member["roles"])
        if name == "case_role":
            option = auth.policy.roles.get(p["option"])
            if not option or rid != option.role_id:
                raise Blocked("role_not_allowed")
            ceiling = option.permission_ceiling
        else:
            if rid not in auth.policy.cosmetic_roles or int(role["permissions"]):
                raise Blocked("not_cosmetic")
            ceiling = 0
        auth.check_delta(target, roles, rid, ceiling)
        present = rid in roles
        fields = {
            "role_id": rid,
            "member_id": target,
            "present": present,
            "permissions": int(role["permissions"]),
            "can_manage": True,
            "assignable": True,
            "safe_overwrites": True,
            "protected": False,
        }
        return Observation(present == want, bool(receipt), fields), (
            "PUT" if want else "DELETE",
            member_path + "/roles/" + rid,
            None,
        )
    if name == "change_nickname":
        auth.require("manage_nicknames")
        desired = {"nick": p["nickname"] or None}
    elif name in {"timeout_member", "remove_timeout"}:
        auth.require("moderate_members")
        if auth.allowed(set(member["roles"]), target) & 8:
            raise Blocked("protected_identity")
        deadline = p.get("until")
        actual = member.get("communication_disabled_until")
        ok = (
            not actual
            if not deadline
            else bool(actual and abs(instant(actual) - instant(deadline)) < 1)
        )
        return Observation(ok, bool(receipt), {"member_id": target}), (
            "PATCH",
            member_path,
            {"communication_disabled_until": deadline},
        )
    elif name in {"move_member", "mute_member", "unmute_member"}:
        voice = await api.get(s, base + "/voice-states/" + target)
        src = voice["channel_id"]
        if src not in auth.policy.managed_channels:
            raise Blocked("voice_scope")
        if name == "move_member":
            auth.require("move_members", src)
            auth.require("connect", p["channel_id"])
            desired = {"channel_id": p["channel_id"]}
        else:
            auth.require("mute_members", src)
            desired = {"mute": name == "mute_member"}
        member = voice
    else:
        raise Blocked("unsupported_operation")
    return Observation(
        all(member.get(k) == v for k, v in desired.items()), bool(receipt), {"member_id": target}
    ), ("PATCH", member_path, desired)


async def guild_changes(
    api: DiscordHTTP, auth: Authority, a: Action, op: str, receipt: str
) -> Evaluation:
    s, p, name = auth.s, a.params, a.kind
    g, c = f"/guilds/{s.guild}", f"/channels/{s.channel}"
    if name == "create_emoji":
        auth.require("create_expressions")
        if receipt:
            created = await api.get(s, g + "/emojis/" + receipt)
            return Observation(created["name"] == p["name"], True, {"id": created["id"]}), None
        if any(row["name"] == p["name"] for row in await api.get(s, g + "/emojis")):
            raise Blocked("same_name_not_proof")
        return Observation(), (
            "POST",
            g + "/emojis",
            {"name": p["name"], "image": p["image"], "roles": []},
        )
    if name == "set_channel_permissions":
        target = p["channel_id"]
        auth.require("manage_roles", target)
        channel = auth.channels[target]
        if target not in auth.policy.managed_channels or channel["type"] not in {0, 5, 15}:
            raise Blocked("channel_not_managed")
        current: Data = next(
            (x for x in channel.get("permission_overwrites", []) if x["id"] == s.guild), {}
        )
        deny, allow = int(current.get("deny", "0")), int(current.get("allow", "0"))
        mask = flags(p["deny"])
        if allow & mask:
            raise Blocked("explicit_allow_conflict")
        return Observation(
            (deny & mask) == mask, bool(receipt), {"id": target, "allow": allow, "deny": deny}
        ), (
            "PUT",
            f"/channels/{target}/permissions/{s.guild}",
            {"type": 0, "allow": str(allow), "deny": str(deny | mask)},
        )
    if name == "edit_role_position":
        rid = p["role_id"]
        role = auth.role(rid)
        lo, hi = sorted((int(role["position"]), p["position"]))
        if (
            rid not in auth.policy.cosmetic_roles
            or hi >= auth.top(auth.bot_roles)
            or any(
                (
                    r["id"] not in auth.policy.cosmetic_roles
                    or int(r["permissions"])
                    or r.get("managed")
                )
                for r in auth.roles.values()
                if lo <= r["position"] <= hi
            )
        ):
            raise Blocked("protected_hierarchy")
        return Observation(
            role["position"] == p["position"],
            bool(receipt),
            {"id": rid, "position": role["position"]},
        ), ("PATCH", g + "/roles", [{"id": rid, "position": p["position"]}])
    if name == "edit_guild":
        auth.require("manage_guild")
        return Observation(auth.server["name"] == p["name"], bool(receipt), {"id": s.guild}), (
            "PATCH",
            g,
            {"name": p["name"]},
        )
    if name in {"create_role", "edit_role", "delete_role"}:
        auth.require("manage_roles")
        rid = p.get("role_id") or receipt
        if rid and name != "create_role" and rid not in auth.policy.cosmetic_roles:
            raise Blocked("role_not_allowed")
        if name == "delete_role":
            if rid not in auth.roles:
                return Observation(True, bool(receipt), {"role_id": rid}), None
            if int(auth.role(rid)["permissions"]) or any(
                ow["id"] == rid
                for ch in auth.channels.values()
                for ow in ch.get("permission_overwrites", [])
            ):
                raise Blocked("not_cosmetic")
            return Observation(), ("DELETE", g + "/roles/" + rid, None)
        if rid:
            role = auth.role(rid)
            if int(role["permissions"]):
                raise Blocked("not_cosmetic")
            same = role["name"] == p["name"] and role.get("color", 0) == p["color"]
            return Observation(same, bool(receipt), {"id": rid}), (
                "PATCH",
                g + "/roles/" + rid,
                {"name": p["name"], "color": p["color"]},
            )
        if any(r["name"] == p["name"] for r in auth.roles.values()):
            raise Blocked("same_name_not_proof")
        return Observation(), (
            "POST",
            g + "/roles",
            {"name": p["name"], "color": p["color"], "permissions": "0"},
        )
    if name in {"create_invite", "delete_invite"}:
        auth.require("manage_channels", s.channel)
        invites = await api.get(s, c + "/invites")
        if name == "delete_invite":
            existing = next((v for v in invites if invite_ref(v["code"]) == p["invite_ref"]), None)
            if not existing:
                return Observation(True, bool(receipt)), None
            if existing.get("inviter", {}).get("id") != auth.bot:
                raise Blocked("not_author")
            return Observation(), ("DELETE", "/invites/" + quote(existing["code"], safe=""), None)
        auth.require("create_instant_invite", s.channel)
        if receipt:
            match = next((v for v in invites if invite_ref(v["code"]) == receipt), None)
            return Observation(bool(match), True), None
        return Observation(), ("POST", c + "/invites", {**p, "unique": True})
    if name in {"create_webhook", "delete_webhook"}:
        auth.require("manage_webhooks", s.channel)
        existing_hooks = await api.get(s, c + "/webhooks")
        rid = p.get("resource_id") or receipt
        hook = next((h for h in existing_hooks if h["id"] == rid), None)
        if name == "delete_webhook":
            if hook and hook.get("user", {}).get("id") != auth.bot:
                raise Blocked("not_author")
            return Observation(hook is None, bool(receipt), {"id": rid}), (
                "DELETE",
                "/webhooks/" + rid,
                None,
            )
        if receipt:
            return Observation(bool(hook and hook["name"] == p["name"]), True, {"id": rid}), None
        return Observation(), ("POST", c + "/webhooks", {"name": p["name"]})
    if name in {"delete_sticker", "delete_emoji"}:
        auth.require("manage_expressions")
        path = g + ("/stickers/" if name == "delete_sticker" else "/emojis/") + p["resource_id"]
        exists = await api.get(s, path, missing=True)
        return Observation(exists is None, bool(receipt), {"id": p["resource_id"]}), (
            "DELETE",
            path,
            None,
        )
    if name in {"create_scheduled_event", "delete_scheduled_event"}:
        auth.require("manage_events")
        path = g + "/scheduled-events"
        if name == "delete_scheduled_event":
            path += "/" + p["resource_id"]
            exists = await api.get(s, path, missing=True)
            return Observation(exists is None, bool(receipt), {"id": p["resource_id"]}), (
                "DELETE",
                path,
                None,
            )
        if receipt:
            actual = await api.get(s, path + "/" + receipt)
            ok = actual["name"] == p["name"] and instant(actual["scheduled_start_time"]) == instant(
                p["start_time"]
            )
            return Observation(ok, True, {"id": receipt}), None
        if instant(p["start_time"]) >= instant(p["end_time"]):
            raise Blocked("invalid_interval")
        return Observation(), (
            "POST",
            path,
            {
                "name": p["name"],
                "description": p["description"],
                "scheduled_start_time": p["start_time"],
                "scheduled_end_time": p["end_time"],
                "privacy_level": 2,
                "entity_type": 3,
                "channel_id": None,
                "entity_metadata": {"location": p["location"]},
            },
        )
    if name in {"create_automod_rule", "edit_automod_rule", "delete_automod_rule"}:
        auth.require("manage_guild")
        path = g + "/auto-moderation/rules"
        rid = p.get("resource_id") or receipt
        rule = await api.get(s, path + "/" + rid, missing=True) if rid else None
        if rule and (rule["creator_id"] != auth.bot or rule["trigger_type"] != 1):
            raise Blocked("rule_not_managed")
        if name == "delete_automod_rule":
            return Observation(rule is None, bool(receipt), {"id": rid}), (
                "DELETE",
                path + "/" + rid,
                None,
            )
        fields = {
            "name": p["name"],
            "enabled": p["enabled"],
            "trigger_metadata": {"keyword_filter": p["keywords"]},
        }
        if name == "edit_automod_rule" and not rule:
            raise Blocked("not_found")
        if rule:
            same = (
                rule["name"] == p["name"]
                and rule["enabled"] == p["enabled"]
                and rule["trigger_metadata"]["keyword_filter"] == p["keywords"]
            )
            return Observation(same, bool(receipt), {"id": rid}), (
                "PATCH",
                path + "/" + rid,
                fields,
            )
        return Observation(), (
            "POST",
            path,
            {**fields, "event_type": 1, "trigger_type": 1, "actions": [{"type": 1}]},
        )
    raise Blocked("unsupported_operation")
