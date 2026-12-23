"""Bind each operation to the authenticated persona. Only ready, armed clients are usable."""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable

from ..config import Settings
from ..domain import Blocked, Data, Scope
from ..effects import Action, Observation, Rejected
from .channels import CHANNELS, channel_check, channel_request
from .permissions import Authority
from .reads import invite_ref, query
from .rest import DiscordHTTP
from .routes import Route, guild_changes, members, messages

MESSAGES = {
    "send_message",
    "reply_message",
    "pin_message",
    "unpin_message",
    "edit_message",
    "delete_message",
    "bulk_delete_messages",
    "add_reaction",
    "crosspost_message",
    "create_thread",
    "edit_thread",
    "archive_thread",
    "unarchive_thread",
    "create_forum_post",
}
MEMBERS = {
    "case_role",
    "assign_role",
    "remove_role",
    "add_roles_bulk",
    "change_nickname",
    "timeout_member",
    "remove_timeout",
    "move_member",
    "mute_member",
    "unmute_member",
    "kick_member",
    "ban_member",
    "unban_member",
}


class DiscordTransport:
    live = True

    def __init__(
        self,
        settings: Settings,
        api: DiscordHTTP,
        ready: Callable[[Scope, str], bool],
        voice: Callable[[Scope], list[str]] | None = None,
    ):
        self.settings = settings
        self.api = api
        self.ready = ready
        self.voice = voice
        self._prepared: OrderedDict[str, tuple[str, str, Route]] = OrderedDict()

    async def access(self, scope: Scope, owner: str) -> bool:
        self.settings.guild(scope)
        return (
            self.settings.deployment == "live"
            and scope.guild in self.settings.armed_guilds
            and self.ready(scope, owner)
        )

    async def query(self, scope: Scope, kind: str, params: Data) -> Data:
        if not await self.access(scope, ""):
            raise Blocked("discord_unavailable", 5)
        if kind == "get_voice_participants":
            if not self.voice:
                raise Blocked("voice_unavailable")
            return {"ids": self.voice(scope)[:25]}
        return await query(self.api, scope, kind, params)

    async def attachment(
        self, scope: Scope, message: str, attachment: str, limit: int
    ) -> tuple[str, str, bytes]:
        from ..artifacts import filename
        from ..web import PublicFetch

        if not self.settings.channel(scope).attachments or not await self.access(scope, ""):
            raise Blocked("attachment_denied")
        current = await self.api.get(scope, f"/channels/{scope.channel}/messages/{message}")
        if current.get("channel_id") != scope.channel or current["id"] != message:
            raise Blocked("not_found")
        for row in current.get("attachments", []):
            if row["id"] != attachment:
                continue
            if row.get("content_type") not in {"image/png", "image/jpeg"}:
                filename(row["filename"])
            if row["size"] > limit:
                raise Blocked("file_too_large")
            page = await PublicFetch().attachment(row["url"], scope.channel, attachment, limit)
            if row["size"] != len(page.body):
                raise Blocked("attachment_changed")
            return row["filename"], page.mime, page.body
        raise Blocked("not_found")

    async def inspect(self, scope: Scope, action: Action, op: str, receipt: str) -> Observation:
        if not await self.access(scope, ""):
            raise Blocked("discord_unavailable", 5)
        auth = await Authority.fetch(self.api, scope)
        route: Route | None = None
        self._prepared.pop(op, None)
        if action.kind in {"open_dm", "send_dm"}:
            recipient = action.params["recipient"]
            if action.kind == "open_dm" and not receipt:
                observation = Observation()
                route = ("POST", "/users/@me/channels", {"recipient_id": recipient})
            else:
                channel = receipt if action.kind == "open_dm" else action.params["channel"]
                if not channel.isdecimal():
                    raise Blocked("dm_unverified")
                dm = await self.api.get(scope, "/channels/" + channel)
                if dm.get("type") != 1 or [p["id"] for p in dm.get("recipients", [])] != [
                    recipient
                ]:
                    raise Blocked("dm_recipient_mismatch")
                if action.kind == "open_dm":
                    observation = Observation(True, True, {"id": channel})
                else:
                    path = f"/channels/{channel}/messages"
                    content = "你要求的回覆已準備好，請到原頻道使用 /tasks 私下查詢。"
                    if receipt:
                        msg = await self.api.get(scope, path + "/" + receipt)
                        observation = Observation(
                            msg["author"]["id"] == auth.bot and msg["content"] == content,
                            True,
                            {"id": receipt},
                        )
                    else:
                        observation = Observation()
                        route = (
                            "POST",
                            path,
                            {
                                "content": content,
                                "nonce": op[:25],
                                "enforce_nonce": True,
                                "allowed_mentions": {"parse": []},
                            },
                        )
        elif action.kind == "operator_sync":
            commands = action.params["commands"]
            path = f"/applications/{auth.bot}/guilds/{scope.guild}/commands"
            actual = await self.api.get(scope, path)

            def shape(items: list[Data]) -> list[tuple[str, str, list[object]]]:
                return [
                    (
                        i["name"],
                        i.get("description", ""),
                        [
                            (o["name"], o["type"], bool(o.get("required")), o.get("options", []))
                            for o in i.get("options", [])
                        ],
                    )
                    for i in sorted(items, key=lambda x: x["name"])
                ]

            if any(
                c["name"] not in {x["name"] for x in commands} or c["type"] != 1 for c in actual
            ):
                raise Blocked("unmanaged_commands")
            observation = Observation(
                shape(actual) == shape(commands), bool(receipt), {"count": len(actual)}
            )
            route = ("PUT", path, commands)
        elif action.kind in CHANNELS:
            observation = channel_check(auth, action, receipt)
            if not receipt and not observation.satisfied:
                route = channel_request(auth, action)
        elif action.kind in MESSAGES:
            observation, route = await messages(self.api, auth, action, op, receipt)
        elif action.kind in MEMBERS:
            observation, route = await members(self.api, auth, action, op, receipt)
        else:
            observation, route = await guild_changes(self.api, auth, action, op, receipt)
        if not receipt and not observation.satisfied and route:
            self._prepared[op] = (scope.key, action.fingerprint, route)
            if len(self._prepared) > 128:
                self._prepared.popitem(last=False)
        return observation

    async def dispatch(self, scope: Scope, action: Action, op: str) -> str:
        prepared = self._prepared.pop(op, None)
        if (
            not prepared
            or prepared[:2] != (scope.key, action.fingerprint)
            or not self.ready(scope, "")
        ):
            raise Rejected("missing_preflight")
        method, path, body = prepared[2]
        result = await self.api.request(scope, method, path, body, op=op)
        if action.kind == "create_invite":
            return invite_ref(result["code"])
        # Only a Discord ID (or an acknowledgement for no-content endpoints)
        # escapes into the effect ledger. Raw webhook objects never leave here.
        rid = str(result.get("id", "")) if isinstance(result, dict) else ""
        return rid if rid.isdecimal() else "ack"
