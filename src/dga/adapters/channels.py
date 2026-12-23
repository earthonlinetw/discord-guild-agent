"""Translate selected channel fields to Discord and compare the actual read-back."""

from __future__ import annotations

from ..domain import Blocked, Data
from ..effects import Action, Observation
from ..tools.channels import fingerprint, snapshot
from .permissions import Authority

CREATES = {
    "create_category": 4,
    "create_channel": 0,
    "create_forum_channel": 15,
    "create_voice_channel": 2,
    "create_stage_channel": 13,
}
CHANNELS = {
    *CREATES,
    "propose_layout",
    "edit_channel",
    "delete_channel",
    "set_channel_slowmode",
    "edit_channel_position",
}


def desired(action: Action) -> tuple[str | None, Data]:
    p = action.params
    if action.kind == "propose_layout":
        return p["id"], p["desired"]
    target = p.get("channel_id") if action.kind in CREATES else action.target
    want: Data = {
        k: p[k]
        for k in ("name", "nsfw", "topic", "tags", "bitrate", "user_limit", "position")
        if k in p
    }
    if action.kind in CREATES:
        want["type"] = CREATES[action.kind]
    if "category_id" in p or p.get("remove_from_category"):
        want["parent_id"] = p.get("category_id")
    if "slowmode_delay" in p or "delay" in p:
        want["rate_limit_per_user"] = p.get("slowmode_delay", p.get("delay"))
    return target, want


def channel_check(auth: Authority, action: Action, receipt: str) -> Observation:
    existing, want = desired(action)
    target = existing or receipt
    if target == auth.policy.recovery_channel and target:
        raise Blocked("protected_channel")
    channel = auth.channels.get(target or "")
    if (
        existing
        and action.kind != "propose_layout"
        and action.kind != "set_channel_slowmode"
        and existing not in auth.policy.managed_channels
    ):
        raise Blocked("channel_not_managed")
    if channel:
        auth.require("manage_channels", str(target))
    else:
        auth.require("manage_channels")
    if action.kind == "delete_channel":
        if (
            channel
            and channel["type"] == 4
            and any(c.get("parent_id") == target for c in auth.channels.values())
        ):
            raise Blocked("nonempty_category")
        return Observation(not channel, bool(receipt), snapshot(channel) if channel else {})
    if target and not channel:
        raise Blocked("missing_channel")
    if parent := want.get("parent_id"):
        if (
            parent == auth.policy.recovery_channel
            or auth.channels.get(parent, {}).get("type") != 4
            or (action.kind != "propose_layout" and parent not in auth.policy.managed_channels)
        ):
            raise Blocked("invalid_parent")
        auth.require("manage_channels", parent)
    kind = channel["type"] if channel else want.get("type")
    if kind not in {0, 2, 4, 13, 15} or ("nsfw" in want and kind not in {0, 15}):
        raise Blocked("unsupported_channel_type")
    if "topic" in want and kind not in {0, 15}:
        raise Blocked("unsupported_topic")
    if "tags" in want:
        if kind != 15 or len(set(want["tags"])) != len(want["tags"]):
            raise Blocked("invalid_tags")
        if channel and any(
            t["name"] not in want["tags"] for t in channel.get("available_tags", [])
        ):
            raise Blocked("tag_removal_not_delegated")
    if channel is None:
        if any(
            c["name"].casefold() == want["name"].casefold()
            and c.get("parent_id") == want.get("parent_id")
            for c in auth.channels.values()
        ):
            raise Blocked("same_name_not_proof")
        return Observation()
    view = snapshot(channel)
    if not want:
        raise Blocked("empty_edit")
    if "nsfw" in want and not isinstance(view["nsfw"], bool):
        raise Blocked("nsfw_unverifiable")
    equal = all(view.get(k) == v for k, v in want.items())
    if (
        not equal
        and not receipt
        and action.params.get("expected")
        and action.params["expected"] != fingerprint(view)
    ):
        raise Blocked("external_change")
    return Observation(equal, bool(receipt), view)


def channel_request(auth: Authority, action: Action) -> tuple[str, str, Data | None]:
    target, want = desired(action)
    body = dict(want)
    if action.kind == "delete_channel":
        return "DELETE", f"/channels/{target}", None
    if "tags" in body:
        tags = auth.channels.get(target or "", {}).get("available_tags", [])
        lookup = {t["name"]: t for t in tags}
        body["available_tags"] = [lookup.get(name, {"name": name}) for name in body.pop("tags")]
    if body.get("type") == 4:
        body.pop("parent_id", None)
    if target:
        body.pop("type", None)
        return "PATCH", f"/channels/{target}", body
    return "POST", f"/guilds/{auth.s.guild}/channels", body
