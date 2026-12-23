"""Scoped domain catalog. No tool accepts a guild, bot, HTTP method, path or raw permission mask."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field

from ..domain import Blocked, Contract, Data, Reason, Result, Snowflake, Work, iso, unpack
from ..effects import Action, charge
from ..queue import guard
from .catalog import Catalog, Empty, Impact, Spec
from .channels import ChannelName, LayoutService, Tags

type Content = Annotated[str, Field(min_length=1, max_length=1900)]
type ShortName = Annotated[str, Field(min_length=1, max_length=80, pattern=r"^[^@\r\n/]+$")]


class Page(Contract):
    limit: int = Field(default=10, ge=1, le=25)


class Search(Page):
    query: Reason


class Message(Contract):
    message_id: Snowflake


class Send(Contract):
    content: Content


class ReplyMessage(Message, Send):
    pass


class DeleteMessages(Contract):
    message_ids: list[Snowflake] = Field(min_length=1, max_length=20)


class Reaction(Message):
    emoji: str = Field(min_length=1, max_length=90, pattern=r"^[^/\s?#%]+$")


class Thread(Message):
    name: ChannelName
    auto_archive_duration: Literal[60, 1440, 4320, 10080] = 1440


class ChangeThread(Contract):
    name: ChannelName | None = None
    auto_archive_duration: Literal[60, 1440, 4320, 10080] | None = None
    slowmode_delay: int | None = Field(default=None, ge=0, le=21600)


class ForumPost(Send):
    title: ChannelName
    tag_ids: list[Snowflake] = Field(default_factory=list, max_length=5)


class Category(Contract):
    name: ChannelName


class Create(Category):
    category_id: Snowflake | None = None


class Voice(Create):
    bitrate: int = Field(default=64000, ge=8000, le=384000)
    user_limit: int = Field(default=0, ge=0, le=99)


class Text(Create):
    nsfw: bool = False
    topic: str = Field(default="", max_length=1024)


class Forum(Text):
    tags: Tags = Field(default_factory=list)


class Edit(Contract):
    channel_id: Snowflake
    name: ChannelName | None = None
    nsfw: bool | None = None
    topic: str | None = Field(default=None, max_length=1024)
    tags: Tags | None = None
    slowmode_delay: int | None = Field(default=None, ge=0, le=21600)
    category_id: Snowflake | None = None
    remove_from_category: bool = False


class Slow(Contract):
    delay: int = Field(ge=0, le=21600)


class ChannelTarget(Contract):
    channel_id: Snowflake


class Position(ChannelTarget):
    position: int = Field(ge=0, le=499)


class ChannelRestrictions(ChannelTarget):
    deny: list[
        Literal["add_reactions", "send_messages", "send_messages_in_threads", "attach_files"]
    ] = Field(min_length=1, max_length=4)


class Member(Contract):
    member_id: Snowflake


class Cosmetic(Contract):
    role_id: Snowflake


class UserRole(Member, Cosmetic):
    pass


class Bulk(Cosmetic):
    member_ids: list[Snowflake] = Field(min_length=1, max_length=20)


class Nickname(Member):
    nickname: str = Field(max_length=32, pattern=r"^[^@\r\n]*$")


class Timeout(Member):
    duration_seconds: int = Field(ge=1, le=2419200)


class CreateRole(Contract):
    name: ShortName
    color: int = Field(default=0, ge=0, le=16777215)


class EditRole(Cosmetic, CreateRole):
    pass


class RolePosition(Cosmetic):
    position: int = Field(ge=1, le=249)


class Move(Member, ChannelTarget):
    pass


class Resource(Contract):
    resource_id: Snowflake


class Entity(Contract):
    name: ShortName


class Schedule(Entity):
    start_time: str = Field(max_length=48)
    end_time: str = Field(max_length=48)
    location: ShortName
    description: str = Field(default="", max_length=500)


class Rule(Entity):
    keywords: list[Annotated[str, Field(min_length=1, max_length=60)]] = Field(
        min_length=1, max_length=20
    )
    enabled: bool = True


class EditRule(Rule, Resource):
    pass


class Days(Contract):
    days: int = Field(default=30, ge=1, le=30)


class Ban(Contract):
    user_id: Snowflake


class Invite(Contract):
    max_age: int = Field(default=3600, ge=60, le=86400)
    max_uses: int = Field(default=1, ge=1, le=10)


class RevokeInvite(Contract):
    invite_ref: str = Field(pattern=r"^[a-f0-9]{24}$")


class DiscordTools:
    def __init__(self, catalog: Catalog):
        self.catalog = catalog
        self.effects = catalog.effects
        self.store = catalog.store
        self.cfg = catalog.settings
        LayoutService(catalog)
        self.messages()
        self.channels()
        self.roles()
        self.moderation()
        self.guild()

    def add(
        self, name: str, group: str, schema: type[Contract], impact: Impact = "read", hint: str = ""
    ) -> None:
        async def execute(work: Work, args: Data, slot: str) -> Result:
            if name not in self.cfg.guild(work.scope).tools or work.scope.case:
                raise Blocked("capability_denied")
            if impact == "read":
                return await self.read(work, name, args)
            return await self.mutate(
                work, name, {k: v for k, v in args.items() if v is not None}, slot, impact
            )

        desc = hint or name.replace("_", " ").capitalize() + " within the delegated scope."
        self.catalog.add(Spec(name, group, desc, schema, execute, impact))

    def messages(self) -> None:
        self.add("send_message", "messages", Send, "publish")
        self.add("reply_message", "messages", ReplyMessage, "publish")
        self.add("add_reaction", "messages", Reaction, "publish")
        self.add(
            "edit_message", "messages", ReplyMessage, "publish", "Edit this bot's own message."
        )
        self.add("delete_message", "messages", Message, "destructive")
        self.add("bulk_delete_messages", "messages", DeleteMessages, "destructive")
        for name in ("pin_message", "unpin_message", "crosspost_message"):
            self.add(name, "messages", Message, "publish")
        self.add(
            "read_image",
            "messages",
            Message,
            hint="List authorized image attachment metadata only.",
        )
        self.add("get_message", "messages", Message)
        self.add("get_channel_history", "messages", Page)
        self.add("search_messages", "messages", Search)
        self.add("get_pinned_messages", "messages", Page)
        self.add("create_thread", "threads", Thread, "publish")
        self.add("create_forum_post", "threads", ForumPost, "publish")
        self.add("edit_thread", "threads", ChangeThread, "mutate")
        for name in ("archive_thread", "unarchive_thread"):
            self.add(name, "threads", Empty, "mutate")
        self.add("list_active_threads", "threads", Empty)

    def channels(self) -> None:
        for name, model in (
            ("create_category", Category),
            ("create_channel", Text),
            ("create_voice_channel", Voice),
            ("create_stage_channel", Create),
            ("create_forum_channel", Forum),
            ("edit_channel", Edit),
            ("edit_channel_position", Position),
            ("set_channel_slowmode", Slow),
        ):
            self.add(name, "channels", model, "mutate")
        self.add("delete_channel", "channels", ChannelTarget, "destructive")
        self.add("get_channel_info", "channels", Empty)
        self.add("list_categories", "channels", Empty)
        self.add("get_voice_participants", "channels", Empty)

    def roles(self) -> None:
        self.add(
            "set_channel_permissions",
            "roles",
            ChannelRestrictions,
            "privilege",
            "Add limited @everyone posting restrictions in a managed channel. Cannot grant access.",
        )
        self.add(
            "edit_role_position",
            "roles",
            RolePosition,
            "privilege",
            "Reorder explicit cosmetic roles without crossing a non-cosmetic role.",
        )
        self.add("list_permissions", "roles", Empty)
        self.add("permission_audit", "roles", Empty)
        self.add("list_roles", "roles", Empty)
        self.add(
            "create_role",
            "roles",
            CreateRole,
            "privilege",
            "Create a cosmetic role with zero permissions.",
        )
        self.add(
            "edit_role", "roles", EditRole, "privilege", "Rename/recolor an approved cosmetic role."
        )
        self.add("delete_role", "roles", Cosmetic, "destructive")
        self.add(
            "assign_role",
            "roles",
            UserRole,
            "privilege",
            "Cosmetic roles only. Management requires an application.",
        )
        self.add("remove_role", "roles", UserRole, "privilege")
        self.add("add_roles_bulk", "roles", Bulk, "privilege")
        self.add("change_nickname", "members", Nickname, "mutate")
        self.add("get_member_info", "members", Member)
        self.add("list_members", "members", Page)

    def moderation(self) -> None:
        for name in ("mute_member", "unmute_member", "remove_timeout"):
            self.add(name, "moderation", Member, "mutate")
        self.add("timeout_member", "moderation", Timeout, "mutate")
        self.add("move_member", "moderation", Move, "mutate")
        self.add("kick_member", "moderation", Member, "destructive")
        self.add(
            "ban_member",
            "moderation",
            Member,
            "destructive",
            "Ban member without deleting history.",
        )
        self.add("unban_member", "moderation", Ban, "mutate")
        self.add("prune_members_preview", "moderation", Days)
        self.add("list_bans", "moderation", Page)
        self.add(
            "create_automod_rule", "moderation", Rule, "mutate", "Create a keyword block rule."
        )
        self.add("edit_automod_rule", "moderation", EditRule, "mutate")
        self.add("delete_automod_rule", "moderation", Resource, "destructive")
        self.add("list_automod_rules", "moderation", Empty)

    def guild(self) -> None:
        for name in (
            "get_server_info",
            "list_webhooks",
            "list_invites",
            "list_emojis",
            "list_available_emojis",
            "list_scheduled_events",
            "list_stickers",
        ):
            self.add(name, "guild", Empty)
        self.add("get_audit_log", "guild", Page)
        self.add("create_scheduled_event", "guild", Schedule, "mutate")
        self.add(
            "create_webhook",
            "guild",
            Entity,
            "mutate",
            "Create a webhook without exposing the credential.",
        )
        self.add("edit_guild", "guild", Entity, "destructive", "Change the guild name.")
        self.add(
            "create_invite",
            "guild",
            Invite,
            "mutate",
            "Create a bounded invite. Only its management reference is returned.",
        )
        self.add("delete_invite", "guild", RevokeInvite, "destructive")
        for name in ("delete_webhook", "delete_emoji", "delete_sticker", "delete_scheduled_event"):
            self.add(name, "guild", Resource, "destructive")

    async def read(self, w: Work, name: str, args: Data) -> Result:
        s = w.scope
        channel = self.cfg.channel(s)
        if (
            name in {"get_message", "get_pinned_messages", "get_channel_history", "search_messages"}
            and not channel.content
        ):
            raise Blocked("content_denied")
        if name == "read_image" and not channel.attachments:
            raise Blocked("attachment_denied")
        if name in {
            "list_members",
            "get_audit_log",
            "list_bans",
            "list_webhooks",
            "list_invites",
            "list_automod_rules",
            "get_voice_participants",
            "get_member_info",
            "permission_audit",
            "prune_members_preview",
        } and (not channel.operations or channel.audience != "private"):
            raise Blocked("private_operations_required")
        await self.store.write(lambda t: charge(t, w, self.effects.queue))
        data = await self.effects.transport.query(s, name, args)
        return Result("success", "scoped_read", data)

    async def mutate(self, w: Work, name: str, args: Data, slot: str, impact: Impact) -> Result:
        s = w.scope
        guild = self.cfg.guild(s)
        source = self.cfg.channel(s)
        if impact == "publish" and not source.publish:
            raise Blocked("publication_denied")
        if impact != "publish" and not source.operations:
            raise Blocked("operations_channel_required")
        if impact == "destructive":
            state = await self.store.read(lambda t: unpack(guard(t, w)["checkpoint"]))
            if name not in guild.destructive or not state.get("plan"):
                raise Blocked("explicit_plan_required")
        if (channel := args.get("channel_id")) and (
            channel not in guild.managed_channels or channel == guild.recovery_channel
        ):
            raise Blocked("channel_not_managed")
        if args.get("category_id") and args["category_id"] not in guild.managed_channels:
            raise Blocked("parent_not_managed")
        if args.get("role_id") and args["role_id"] not in guild.cosmetic_roles:
            raise Blocked("role_not_allowed")
        if args.get("member_id") in guild.operators or args.get("user_id") in guild.operators:
            raise Blocked("protected_identity")
        if name in {"bulk_delete_messages", "add_roles_bulk"}:
            return await self.bulk(w, name, args, slot)
        if name == "timeout_member":
            start = await self.store.read(lambda t: guard(t, w)["created"])
            args["until"] = iso(start + args["duration_seconds"])
        if name == "edit_channel" and args.get("category_id") and args.get("remove_from_category"):
            raise Blocked("ambiguous_parent")
        target = args.get("channel_id", s.channel)
        if name.startswith("create_") and name not in {
            "create_thread",
            "create_invite",
            "create_webhook",
            "create_forum_post",
        }:
            target = "create:" + args.get("name", name).casefold()
        elif "member_id" in args:
            target = "member:" + args["member_id"]
        elif "resource_id" in args:
            target = "resource:" + args["resource_id"]
        elif "role_id" in args:
            target = "role:" + args["role_id"]
        elif name == "edit_guild":
            target = "guild:" + s.guild
        return await self.effects.perform(w, slot, Action(name, target, args))

    async def bulk(self, w: Work, name: str, args: Data, slot: str) -> Result:
        is_role = name == "add_roles_bulk"
        ids = args["member_ids" if is_role else "message_ids"]
        if len(ids) > self.cfg.limits.mutations or len(set(ids)) != len(ids):
            raise Blocked("blast_radius")
        if is_role and set(self.cfg.guild(w.scope).operators).intersection(ids):
            raise Blocked("protected_identity")
        items = []
        for item in ids:
            params = (
                {"member_id": item, "role_id": args["role_id"]} if is_role else {"message_id": item}
            )
            target = "member:" + item if is_role else w.scope.channel
            try:
                result = await self.effects.perform(
                    w, slot + ":" + item, Action(name, target, params)
                )
            except Blocked as exc:
                result = Result("blocked", exc.code, retry_after=exc.retry_after)
            items.append({"id": item, "status": result.status, "verified": result.verified})
            if result.retry_after:
                return Result(
                    "partial", "rate_limited", {"items": items}, retry_after=result.retry_after
                )
        ok = all(x["verified"] for x in items)
        return Result(
            "success" if ok else "partial",
            "verified" if ok else "incomplete",
            {"items": items},
            verified=ok,
        )
