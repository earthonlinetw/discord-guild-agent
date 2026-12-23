"""Compute a fresh permission snapshot for each sensitive operation."""

from __future__ import annotations

from dataclasses import dataclass

import discord

from ..config import Guild
from ..domain import Blocked, Data, Scope
from .rest import DiscordHTTP


def flags(names: list[str]) -> int:
    permission = discord.Permissions.none()
    for name in names:
        if name not in discord.Permissions.VALID_FLAGS:
            raise Blocked("unknown_permission")
        setattr(permission, name, True)
    return int(permission.value)


@dataclass(slots=True)
class Authority:
    s: Scope
    policy: Guild
    bot: str
    owner: str
    roles: dict[str, Data]
    bot_roles: set[str]
    channels: dict[str, Data]
    server: Data

    @classmethod
    async def fetch(cls, api: DiscordHTTP, s: Scope) -> Authority:
        policy = api.settings.guild(s)
        bot = api.settings.agents[s.agent].bot_id
        if not bot:
            raise Blocked("bot_unconfigured")
        base = f"/guilds/{s.guild}"
        server = await api.get(s, base)
        me = await api.get(s, base + "/members/" + bot)
        channels = await api.get(s, base + "/channels")
        if (
            str(server["id"]) != s.guild
            or str(me["user"]["id"]) != bot
            or not me["user"].get("bot")
        ):
            raise Blocked("bot_identity")
        inventory = {str(c["id"]): c for c in channels if str(c["guild_id"]) == s.guild}
        if s.channel not in inventory:
            thread = await api.get(s, f"/channels/{s.channel}")
            parent = inventory.get(str(thread.get("parent_id")))
            if (
                thread.get("type") not in {10, 11, 12}
                or not parent
                or str(thread["guild_id"]) != s.guild
            ):
                raise Blocked("channel_scope")
            if thread["type"] == 12:
                await api.get(s, f"/channels/{s.channel}/thread-members/@me")
            inventory[s.channel] = {
                **thread,
                "permission_overwrites": parent.get("permission_overwrites", []),
            }
        result = cls(
            s,
            policy,
            bot,
            str(server["owner_id"]),
            {str(r["id"]): r for r in server["roles"]},
            set(me["roles"]),
            inventory,
            server,
        )
        result.require("view_channel", s.channel)
        public = (
            bool(result.allowed(set(), s.guild, s.channel) & flags(["view_channel"]))
            and inventory[s.channel]["type"] != 12
        )
        if public != (policy.channels[s.channel].audience == "public"):
            raise Blocked("audience_changed")
        return result

    def allowed(self, roles: set[str], user: str, channel: str | None = None) -> int:
        role_ids = roles | {self.s.guild}
        if not role_ids <= self.roles.keys():
            raise Blocked("incomplete_roles")
        bits = 0
        for rid in role_ids:
            bits |= int(self.roles[rid]["permissions"])
        if user == self.owner or bits & 8:
            return int(discord.Permissions.all().value)
        if channel is None:
            return bits
        if channel not in self.channels:
            raise Blocked("channel_scope")
        rules = self.channels[channel].get("permission_overwrites", [])
        for group in ({self.s.guild}, roles - {self.s.guild}, {user}):
            allow = deny = 0
            for rule in rules:
                if str(rule["id"]) in group:
                    allow |= int(rule["allow"])
                    deny |= int(rule["deny"])
            bits = (bits & ~deny) | allow
        return bits

    def require(self, name: str, channel: str | None = None) -> None:
        bit = flags([name])
        if not self.allowed(self.bot_roles, self.bot, channel) & bit:
            raise Blocked("missing_permission")

    def top(self, roles: set[str]) -> int:
        return max(int(self.roles[rid]["position"]) for rid in roles | {self.s.guild})

    def member(self, person: Data, target: str) -> None:
        if (
            person["user"].get("bot")
            or str(person["user"]["id"]) != target
            or target in {*self.policy.operators, self.owner, self.bot}
            or set(person["roles"]).intersection(self.policy.protected_roles)
            or self.top(set(person["roles"])) >= self.top(self.bot_roles)
        ):
            raise Blocked("protected_identity")

    def role(self, rid: str) -> Data:
        self.require("manage_roles")
        role = self.roles.get(rid)
        if (
            not role
            or role.get("managed")
            or rid == self.s.guild
            or rid in self.policy.protected_roles
            or rid in self.bot_roles
            or int(role["position"]) >= self.top(self.bot_roles)
        ):
            raise Blocked("role_hierarchy_or_scope")
        return role

    def check_delta(self, user: str, roles: set[str], role: str, ceiling: int) -> None:
        # Evaluate both states even when the role is already present.
        for channel in [None, *self.channels]:
            before = self.allowed(roles - {role}, user, channel)
            after = self.allowed(roles | {role}, user, channel)
            if (before ^ after) & ~ceiling or (
                channel and channel == self.policy.recovery_channel and before != after
            ):
                raise Blocked("overwrite_drift")
        if self.policy.recovery_channel and self.policy.recovery_channel not in self.channels:
            raise Blocked("recovery_unverified")
