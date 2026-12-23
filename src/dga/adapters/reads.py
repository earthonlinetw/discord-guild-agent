"""Allowlisted read projections. Never return raw API objects, signed links or webhook tokens."""

from __future__ import annotations

import hashlib

import discord

from ..domain import Blocked, Data, Scope, minimize
from ..tools.channels import snapshot
from .permissions import Authority
from .rest import DiscordHTTP


def invite_ref(code: str) -> str:
    return hashlib.sha256(code.encode()).hexdigest()[:24]


def brief(row: Data, *fields: str) -> Data:
    return {
        k: minimize(v, 120) if isinstance(v, str) else v
        for k in fields
        if isinstance(v := row.get(k), str | int | bool)
    }


def message(row: Data) -> Data:
    return {"id": row["id"], "author": row["author"]["id"], "text": minimize(row["content"], 600)}


async def query(api: DiscordHTTP, s: Scope, name: str, p: Data) -> Data:
    g = f"/guilds/{s.guild}"
    c = f"/channels/{s.channel}"
    limit = p.get("limit", 20)
    cfg = api.settings.guild(s)
    auth = await Authority.fetch(api, s)
    if name == "get_server_info":
        return brief(auth.server, "id", "name", "verification_level", "nsfw_level")
    if name == "get_channel_info":
        return snapshot(auth.channels[s.channel])
    if name == "layout_read":
        target = auth.channels.get(p["channel_id"])
        if not target or target["id"] == cfg.recovery_channel:
            raise Blocked("not_found")
        return snapshot(target)
    if name in {"list_categories", "inventory"}:
        items = [
            snapshot(ch)
            for cid, ch in auth.channels.items()
            if cid != cfg.recovery_channel
            and (name == "inventory" or (cid in cfg.managed_channels and ch["type"] == 4))
        ]
        return {"items": items if name == "inventory" else items[:limit]}
    if name in {
        "get_message",
        "get_channel_history",
        "get_pinned_messages",
        "search_messages",
        "read_image",
    }:
        auth.require("read_message_history", s.channel)
        if name == "get_pinned_messages":
            pins = await api.get(s, c + "/messages/pins", {"limit": limit})
            return {"items": [message(m["message"]) for m in pins["items"]]}
        if name in {"get_message", "read_image"}:
            m = await api.get(s, c + "/messages/" + p["message_id"])
            if name == "read_image":
                return {
                    "items": [
                        brief(a, "id", "filename", "content_type", "size", "width", "height")
                        for a in m.get("attachments", [])
                        if a.get("content_type", "").startswith("image/")
                    ]
                }
            return message(m)
        rows = await api.get(
            s, c + "/messages", {"limit": 50 if name == "search_messages" else limit}
        )
        return {
            "items": [
                message(m) for m in rows if p.get("query", "").casefold() in m["content"].casefold()
            ][:limit]
        }
    if name == "permission_audit":
        return {
            "bot_permissions": str(auth.allowed(auth.bot_roles, auth.bot, s.channel)),
            "overwrites": [
                brief(o, "id", "type", "allow", "deny")
                for o in auth.channels[s.channel].get("permission_overwrites", [])
            ][:limit],
        }
    if name == "list_permissions":
        return {"names": sorted(discord.Permissions.VALID_FLAGS)}
    if name == "list_roles":
        return {
            "items": [
                brief(r, "id", "name", "position", "permissions", "managed")
                for r in auth.roles.values()
                if r["id"] not in cfg.protected_roles
            ][:limit]
        }
    if name in {"get_member_info", "list_members"}:
        members = (
            [await api.get(s, g + "/members/" + p["member_id"])]
            if name == "get_member_info"
            else await api.get(s, g + "/members", {"limit": limit})
        )
        return {
            "items": [
                {
                    "id": m["user"]["id"],
                    "bot": m["user"].get("bot", False),
                    "nickname": minimize(m.get("nick") or "", 80),
                }
                for m in members
            ]
        }
    if name == "get_audit_log":
        auth.require("view_audit_log")
        rows = await api.get(s, g + "/audit-logs", {"limit": limit})
        return {
            "items": [brief(a, "id", "action_type", "target_id") for a in rows["audit_log_entries"]]
        }
    if name == "list_active_threads":
        rows = await api.get(s, g + "/threads/active")
        return {
            "items": [
                brief(t, "id", "parent_id", "name", "type")
                for t in rows["threads"]
                if t.get("parent_id") == s.channel and t["type"] != 12
            ][:limit]
        }
    if name == "list_invites":
        return {
            "items": [
                {"invite_ref": invite_ref(i["code"]), "uses": i.get("uses")}
                for i in (await api.get(s, c + "/invites"))[:limit]
            ]
        }
    if name == "list_bans":
        return {
            "items": [
                {"id": b["user"]["id"]} for b in await api.get(s, g + "/bans", {"limit": limit})
            ]
        }
    if name == "prune_members_preview":
        return brief(await api.get(s, g + "/prune", {"days": p["days"]}), "pruned")
    routes = {
        "list_emojis": g + "/emojis",
        "list_available_emojis": g + "/emojis",
        "list_stickers": g + "/stickers",
        "list_webhooks": c + "/webhooks",
        "list_automod_rules": g + "/auto-moderation/rules",
        "list_scheduled_events": g + "/scheduled-events",
    }
    if name in routes:
        rows = await api.get(s, routes[name])
        return {
            "items": [
                brief(r, "id", "name", "type", "enabled", "status", "scheduled_start_time")
                for r in rows[:limit]
            ]
        }
    raise Blocked("unsupported_read")
