"""discord.py supplies authenticated events only. No automatic sync or outbound agent sends."""

from __future__ import annotations

import hashlib
from collections.abc import Iterable
from typing import Any

import discord
from discord import app_commands

from ..app import App
from ..config import Settings, credential
from ..domain import Blocked, Data, Event, Outcome, Scope, Work, minimize, pack, uid
from ..effects import Action
from ..queue import enqueue
from ..store import Tx
from .commands import register


def intents_for(settings: Settings, agent: str) -> discord.Intents:
    intents = discord.Intents.none()
    intents.guilds = True
    intents.guild_messages = True
    for g in settings.guilds.values():
        if agent not in g.agents:
            continue
        intents.message_content |= any(c.content or c.attachments for c in g.channels.values())
        # Required to invalidate cached audience membership for private channels.
        intents.members |= bool(g.roles) or any(
            c.audience == "private" or any(e.startswith("member.") for e in c.events)
            for c in g.channels.values()
        )
        intents.voice_states |= "get_voice_participants" in g.tools
        intents.moderation |= any("audit.created" in c.events for c in g.channels.values())
    return intents


def recipients(
    settings: Settings, guild: str, mentions: Iterable[str], replied_to: str | None
) -> tuple[list[str], bool]:
    policy = settings.guilds[guild]
    targets = set(mentions)
    if replied_to:
        targets.add(replied_to)
    directed = [a for a in policy.agents if settings.agents[a].bot_id in targets]
    return (directed, True) if directed else ([policy.primary], False)


def channel_view(channel: Any) -> Data:
    return {
        "type": str(channel.type),
        "parent_id": str(
            getattr(channel, "parent_id", None) or getattr(channel, "category_id", None) or ""
        ),
        "nsfw": getattr(channel, "nsfw", None),
        "tags": [str(t.id) for t in getattr(channel, "available_tags", [])],
        "overwrites": {
            str(k.id): [p.value for p in v.pair()]
            for k, v in getattr(channel, "overwrites", {}).items()
        },
    }


class AgentClient(discord.Client):
    def __init__(self, app: App, agent: str):
        super().__init__(
            intents=intents_for(app.settings, agent),
            allowed_mentions=discord.AllowedMentions.none(),
        )
        self.app = app
        self.agent = agent
        self.tree: app_commands.CommandTree[discord.Client] = app_commands.CommandTree(
            self, fallback_to_global=False
        )
        register(app, agent, self.tree)
        for guild, g in app.settings.guilds.items():
            if agent in g.agents and guild in app.settings.armed_guilds:
                self.tree.copy_global_to(guild=discord.Object(int(guild)))
        self.bound = False

    async def connect_bot(self) -> None:
        persona = self.app.settings.agents[self.agent]
        if self.app.settings.deployment != "live" or not persona.bot_token_env:
            raise Blocked("not_live")
        await self.start(credential(persona.bot_token_env))

    def accepts(self, guild: str) -> bool:
        g = self.app.settings.guilds.get(guild)
        return bool(
            self.bound and g and self.agent in g.agents and guild in self.app.settings.armed_guilds
        )

    async def on_ready(self) -> None:
        if not self.user or str(self.user.id) != self.app.settings.agents[self.agent].bot_id:
            await self.close()
            raise Blocked("unexpected_bot")
        self.bound = True
        for guild in self.guilds:
            gid = str(guild.id)
            if not self.accepts(gid):
                continue
            cfg = self.app.settings.guilds[gid]
            for cid in dict.fromkeys([*cfg.channels, *cfg.managed_channels]):
                channel = guild.get_channel_or_thread(int(cid))
                if channel:
                    await self.app.journal.observe(gid, cid, "channel", channel_view(channel))
            for role in guild.roles:
                await self.app.journal.observe(
                    gid,
                    str(role.id),
                    "role",
                    {
                        "permissions": role.permissions.value,
                        "position": role.position,
                    },
                )

            def ready(t: Tx, key: str = gid) -> None:
                t.audit(key, "gateway", self.agent, "ready")

            await self.app.store.write(ready)

    async def on_disconnect(self) -> None:
        self.bound = False
        for gid in self.app.settings.armed_guilds:

            def stale(t: Tx, key: str = gid) -> None:
                t.run("UPDATE world SET stale=1 WHERE guild=?", (key,))

            await self.app.store.write(stale)

    async def on_resumed(self) -> None:
        await self.on_ready()

    async def on_error(self, event_method: str, *args: Any, **kwargs: Any) -> None:
        # The library default prints a traceback, sometimes with request bodies.
        await self.app.store.write(lambda t: t.audit("*", "gateway", self.agent, "event_error"))

    async def on_message(self, message: discord.Message) -> None:
        if not message.guild:
            return
        gid, cid = str(message.guild.id), str(message.channel.id)
        if not self.accepts(gid):
            return
        g = self.app.settings.guilds[gid]
        c = g.channels.get(cid)
        if not c:
            return
        other_bot = message.author.bot or bool(message.webhook_id)
        reply = None
        if message.reference:
            author = getattr(message.reference.resolved, "author", None)
            if author:
                reply = str(author.id)
            elif message.reference.message_id:
                message_id = str(message.reference.message_id)
                prior = await self.app.store.read(
                    lambda t: t.one(
                        """SELECT scope FROM effects WHERE receipt=? AND kind IN ('send_message','reply_message')
                       AND state='verified'""",
                        (message_id,),
                    )
                )
                if prior:
                    prior_scope = Scope.parse(prior["scope"])
                    if (prior_scope.guild, prior_scope.channel) == (gid, cid):
                        reply = self.app.settings.agents[prior_scope.agent].bot_id
        targets, direct = recipients(
            self.app.settings, gid, [str(m.id) for m in message.mentions], reply
        )
        if self.agent not in targets and not other_bot:
            return
        if other_bot and self.agent != g.primary:
            return
        body = ""
        if c.content and not other_bot:
            body = message.content
            extras = [
                minimize(f"{e.title or ''} {e.description or ''}", 300) for e in message.embeds[:3]
            ]
            body = "\n".join([body, *extras])
        event = Event(
            scope=Scope(guild=gid, channel=cid, agent=self.agent),
            kind="message.created",
            at=message.created_at.timestamp(),
            actor=str(message.author.id),
            message_id=str(message.id),
            source_key=str(message.id),
            text=minimize(body, 6000),
            direct=direct and not other_bot,
            responder=targets[0],
            own=other_bot,
            attachments=[str(a.id) for a in message.attachments[:10]] if c.attachments else [],
        )
        await self.app.journal.accept(event)

    async def _revision(
        self,
        guild: int | None,
        channel: int,
        mid: int,
        kind: str,
        body: str = "",
        revision: str = "",
        own: bool = False,
    ) -> None:
        gid, cid = str(guild), str(channel)
        if not self.accepts(gid):
            return
        policy = self.app.settings.guilds[gid]
        if cid not in policy.channels or self.agent != policy.primary:
            return
        await self.app.journal.accept(
            Event(
                scope=Scope(guild=gid, channel=cid, agent=self.agent),
                kind=kind,
                message_id=str(mid),
                source_key=str(mid),
                text=minimize(body, 6000),
                revision=revision,
                own=own,
            )
        )

    async def on_raw_message_edit(self, payload: discord.RawMessageUpdateEvent) -> None:
        data = payload.data
        if "content" not in data:
            return
        body = data.get("content") or ""
        revision = data.get("edited_timestamp") or hashlib.sha256(body.encode()).hexdigest()
        await self._revision(
            payload.guild_id,
            payload.channel_id,
            payload.message_id,
            "message.edited",
            body,
            revision,
            bool(data.get("author", {}).get("bot", False)),
        )

    async def on_raw_message_delete(self, payload: discord.RawMessageDeleteEvent) -> None:
        await self._revision(
            payload.guild_id, payload.channel_id, payload.message_id, "message.deleted"
        )

    async def on_raw_bulk_message_delete(self, payload: discord.RawBulkMessageDeleteEvent) -> None:
        for mid in payload.message_ids:
            await self._revision(payload.guild_id, payload.channel_id, mid, "message.deleted")

    async def _change(
        self,
        guild: discord.Guild,
        kind: str,
        resource: int,
        view: Data,
        *,
        actor: str | None = None,
        own: bool = False,
    ) -> None:
        gid = str(guild.id)
        if not self.accepts(gid):
            return
        g = self.app.settings.guilds[gid]
        if g.primary != self.agent or str(resource) == g.recovery_channel:
            return
        if kind.startswith(("channel.", "thread.")) and (
            str(resource) not in g.channels
            and str(resource) not in g.managed_channels
            and not await self.app.store.read(
                lambda t: t.scalar(
                    "SELECT 1 FROM layout_bindings WHERE guild=? AND resource=?",
                    (gid, str(resource)),
                )
            )
        ):
            # Only an explicitly subscribed operations channel can receive a
            # minimized change signal, not the ACL/member list of an unrelated room.
            view = {k: v for k, v in view.items() if k in {"type", "deleted", "nsfw"}}
            if not any(kind in c.events for c in g.channels.values()):
                return
        if kind.startswith(("role.", "channel.", "thread.", "guild.")):
            await self.app.journal.observe(gid, str(resource), kind.split(".")[0], view)
        for cid, c in g.channels.items():
            if kind not in c.events or not c.operations or c.audience != "private":
                continue
            change = minimize(pack({"resource": str(resource), "state": view}), 1000)
            # Discord supplies no stable revision for every resource update.
            # Coalesce identical observations within a short receipt window.
            digest = hashlib.sha256(change.encode()).hexdigest()[:20]
            revision = f"{int(self.app.store.clock() // 2)}:{digest}"
            await self.app.journal.accept(
                Event(
                    scope=Scope(guild=gid, channel=cid, agent=self.agent),
                    kind=kind,
                    source_key=str(resource),
                    revision=revision,
                    actor=actor,
                    text=change,
                    own=own,
                )
            )
            break

    async def on_guild_channel_create(self, channel: discord.abc.GuildChannel) -> None:
        await self._change(channel.guild, "channel.created", channel.id, channel_view(channel))

    async def on_guild_channel_update(
        self, before: discord.abc.GuildChannel, after: discord.abc.GuildChannel
    ) -> None:
        await self._change(after.guild, "channel.updated", after.id, channel_view(after))

    async def on_guild_channel_delete(self, channel: discord.abc.GuildChannel) -> None:
        await self._change(channel.guild, "channel.deleted", channel.id, {"deleted": True})

    async def on_thread_create(self, thread: discord.Thread) -> None:
        await self._change(thread.guild, "thread.created", thread.id, channel_view(thread))

    async def on_thread_update(self, before: discord.Thread, after: discord.Thread) -> None:
        await self._change(after.guild, "thread.updated", after.id, channel_view(after))

    async def on_thread_delete(self, thread: discord.Thread) -> None:
        await self._change(thread.guild, "thread.deleted", thread.id, {"deleted": True})

    async def on_guild_role_create(self, role: discord.Role) -> None:
        await self._change(
            role.guild,
            "role.created",
            role.id,
            {"permissions": role.permissions.value, "position": role.position},
        )

    async def on_guild_role_update(self, before: discord.Role, after: discord.Role) -> None:
        await self._change(
            after.guild,
            "role.updated",
            after.id,
            {"permissions": after.permissions.value, "position": after.position},
        )

    async def on_guild_role_delete(self, role: discord.Role) -> None:
        await self._change(role.guild, "role.deleted", role.id, {"deleted": True})

    async def on_guild_update(self, before: discord.Guild, after: discord.Guild) -> None:
        await self._change(
            after, "guild.updated", after.id, {"verification": str(after.verification_level)}
        )

    async def on_member_join(self, member: discord.Member) -> None:
        await self._change(member.guild, "member.joined", member.id, {}, actor=str(member.id))

    async def on_member_remove(self, member: discord.Member) -> None:
        await self._change(member.guild, "member.left", member.id, {}, actor=str(member.id))

    async def on_member_update(self, before: discord.Member, after: discord.Member) -> None:
        delta = set(before.roles) ^ set(after.roles)
        if delta:
            gid, user = str(after.guild.id), str(after.id)
            if not self.accepts(gid) or self.app.settings.guilds[gid].primary != self.agent:
                return
            removed = {str(r.id) for r in delta if r not in after.roles}
            if removed:
                await self.app.store.write(
                    lambda t: t.run(
                        """UPDATE wakeups SET due=min(due,?) WHERE kind='case_review' AND state='scheduled'
                       AND scope IN (SELECT scope FROM cases WHERE guild=? AND applicant=?
                       AND phase IN ('trial','retained') AND role_id IN (SELECT value FROM json_each(?)))""",
                        (t.now, gid, user, pack(sorted(removed))),
                    )
                )
            own = False
            if len(delta) == 1:
                role = str(next(iter(delta)).id)
                own = bool(
                    await self.app.store.read(
                        lambda t: t.scalar(
                            """SELECT 1 FROM effects WHERE resource=? AND kind='case_role' AND state='verified'
                       AND updated>=? AND code='attributed' AND json_extract(observed,'$.present')=?""",
                            (
                                f"{gid}:membership:{user}:{role}",
                                t.now - 10,
                                int(role not in removed),
                            ),
                        )
                    )
                )
            await self._change(
                after.guild,
                "member.updated",
                after.id,
                {"role_changes": len(delta)},
                actor=str(after.id),
                own=own,
            )

    async def on_audit_log_entry_create(self, entry: discord.AuditLogEntry) -> None:
        bots = {p.bot_id for p in self.app.settings.agents.values() if p.bot_id}
        await self._change(
            entry.guild,
            "audit.created",
            entry.id,
            {"action": entry.action.name},
            actor=str(entry.user_id) if entry.user_id else None,
            own=str(entry.user_id) in bots,
        )


class Clients:
    def __init__(self) -> None:
        self.bots: dict[str, AgentClient] = {}

    async def request_sync(self, app: App) -> None:
        """Called only by an explicit live startup flag, never on ready/reconnect."""
        if app.settings.deployment != "live":
            raise Blocked("not_live")
        session = uid()

        async def sync(w: Work) -> Outcome:
            if w.payload.get("operator_session") != session:
                raise Blocked("fresh_sync_required")
            tree = self.bots[w.scope.agent].tree
            guild = discord.Object(int(w.scope.guild))
            commands = [cmd.to_dict(tree) for cmd in tree.get_commands(guild=guild)]
            if not commands:
                raise Blocked("missing_commands")
            result = await app.effects.perform(
                w, "sync", Action("operator_sync", w.scope.guild, {"commands": commands})
            )
            return Outcome("completed" if result.ok else "blocked", result.summary)

        app.queue.handlers["operator_sync"] = sync

        def queue_sync(tx: Tx) -> None:
            for gid in app.settings.armed_guilds:
                cfg = app.settings.guilds[gid]
                for name in cfg.agents:
                    if name in self.bots:
                        scope = Scope(guild=gid, agent=name, channel=next(iter(cfg.channels)))
                        enqueue(
                            tx,
                            scope,
                            "operator_sync",
                            f"sync:{scope.key}:{session}",
                            "Register scoped commands",
                            priority=20,
                            payload={"operator_session": session},
                        )

        await app.store.write(queue_sync)

    def ready(self, s: Scope, owner: str) -> bool:
        client = self.bots.get(s.agent)
        if not client or not client.accepts(s.guild) or not client.is_ready():
            return False
        guild = client.get_guild(int(s.guild))
        if not guild:
            return False
        channel = guild.get_channel_or_thread(int(s.channel))
        if not channel or not guild.me or not channel.permissions_for(guild.me).view_channel:
            return False
        policy = client.app.settings.channel(s)
        public = channel.permissions_for(guild.default_role).view_channel and not (
            isinstance(channel, discord.Thread) and channel.is_private()
        )
        if public != (policy.audience == "public"):
            return False
        if owner and policy.audience == "private":
            member = guild.get_member(int(owner))
            if not member or not channel.permissions_for(member).view_channel:
                return False
            if (
                isinstance(channel, discord.Thread)
                and channel.is_private()
                and not any(m.id == member.id for m in channel.members)
            ):
                return False
        return True

    def voice(self, s: Scope) -> list[str]:
        channel = self.bots[s.agent].get_channel(int(s.channel))
        if (
            not isinstance(channel, (discord.VoiceChannel, discord.StageChannel))
            or str(channel.guild.id) != s.guild
        ):
            raise Blocked("not_voice")
        return [str(m.id) for m in channel.members]
