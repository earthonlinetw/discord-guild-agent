"""Real HTTP adapter with a recording in-process transport, never real bot tokens."""

import json

import httpx
import pytest

from src.dga.adapters.discord import DiscordTransport
from src.dga.adapters.rest import DiscordHTTP
from src.dga.app import App
from src.dga.config import Settings
from src.dga.domain import Blocked, pack
from src.dga.queue import enqueue


class BotAPI:
    def __init__(self):
        self.channel = {"id": "11", "guild_id": "1", "type": 0, "name": "test", "nsfw": False}
        self.channels = [
            self.channel,
            {**self.channel, "id": "12", "name": "public"},
            {**self.channel, "id": "111", "name": "recovery"},
        ]
        self.channel["permission_overwrites"] = [{"id": "1", "deny": "1024", "allow": "0"}]
        self.roles = [
            {"id": "1", "position": 0, "permissions": "1024"},
            {"id": "8", "position": 10, "permissions": "8"},
            {"id": "17", "position": 2, "permissions": "0"},
        ]
        self.target = {"user": {"id": "7"}, "roles": []}
        self.hooks = []
        self.writes = []
        self.messages = []
        self.failure = None
        self.lost = False

    def __call__(self, r):
        assert r.url.host == "discord.com"
        path = r.url.path.removeprefix("/api/v10")
        if r.method != "GET":
            self.writes.append((r.method, path))
            if self.failure:
                return httpx.Response(self.failure, json={"retry_after": 9})
        if path == "/guilds/1":
            result = {"id": "1", "roles": self.roles, "owner_id": "99"}
        elif path == "/guilds/1/members/10":
            result = {"user": {"id": "10", "bot": True}, "roles": ["8"]}
        elif path == "/guilds/1/members/7":
            result = self.target
        elif path == "/guilds/1/members/7/roles/17":
            self.target["roles"] = ["17"] if r.method == "PUT" else []
            return httpx.Response(204)
        elif path == "/guilds/1/channels":
            if r.method == "POST":
                result = {**json.loads(r.content), "id": "30", "guild_id": "1"}
                self.channels.append(result)
            else:
                result = self.channels
        elif path == "/channels/30" and r.method == "PATCH":
            self.channels[-1].update(json.loads(r.content))
            result = self.channels[-1]
        elif path == "/channels/11/webhooks":
            if r.method == "POST":
                result = {
                    "id": "88",
                    "name": "synthetic",
                    "token": "private-sentinel",
                    "url": "private-sentinel",
                }
                self.hooks.append(result)
            else:
                result = self.hooks
        elif path == "/channels/11/messages":
            if r.method == "POST":
                result = {
                    **json.loads(r.content),
                    "id": "555",
                    "channel_id": "11",
                    "author": {"id": "10"},
                }
                self.messages.append(result)
                if self.lost:
                    raise httpx.ReadTimeout("simulated")
            else:
                result = self.messages
        elif path == "/channels/11/messages/555":
            result = self.messages[-1]
        else:
            raise AssertionError("unregistered test request")
        return httpx.Response(200, json=result)


@pytest.fixture
async def live_shape(config, provider, clock):
    # Only use a mock transport. No network or runtime config is read.
    config.update(
        deployment="live",
        armed_guilds=["1"],
        agents={"A": {"bot_id": "10", "bot_token_env": "TEST_REF"}},
    )
    del config["guilds"]["2"]
    g = config["guilds"]["1"]
    g.update(
        agents=["A"],
        recovery_channel="111",
        managed_channels=["30"],
        tools=["create_webhook", "list_webhooks", "create_forum_channel", "edit_channel"],
        roles={"mod": {"role_id": "17", "eligibility": "fixture", "permission_ceiling": 0}},
    )
    g["channels"]["11"].update(operations=True, audience="private")
    g["channels"]["12"].update(operations=True, audience="public")
    for m in config["models"].values():
        m.update(endpoint="https://mock.invalid/v1", data=["private", "case"])
    cfg = Settings.model_validate(config)
    recorder = BotAPI()
    api = DiscordHTTP(cfg, transport=httpx.MockTransport(recorder), secret=lambda k: "synthetic")
    transport = DiscordTransport(cfg, api, lambda s, actor: True)
    app = App(cfg, transport, provider, clock)
    await app.open(create=True)
    app.effects.authorized.add("1")
    try:
        yield app, recorder
    finally:
        await app.close()
        await api.close()


async def test_t11_lost_response_nonce_and_no_second_wire_attempt(live_shape, direct, provider):
    app, recorder = live_shape
    recorder.lost = True
    await app.journal.accept(direct)
    provider.answers.append({"resolution": "answer", "message": "synthetic"})
    assert (await app.queue.run_one()).state == "completed"
    assert recorder.writes == [("POST", "/channels/11/messages")]
    msg = recorder.messages[0]
    assert msg["enforce_nonce"] and len(msg["nonce"]) <= 25
    assert msg["message_reference"]["message_id"] == direct.message_id
    assert msg["allowed_mentions"] == {"parse": [], "replied_user": False}


@pytest.mark.parametrize("code", [429, 500, 502, 504])
async def test_t28_t39_no_implicit_retry(live_shape, direct, provider, code):
    app, recorder = live_shape
    recorder.failure = code
    await app.journal.accept(direct)
    provider.answers.append({"resolution": "answer", "message": "test"})
    outcome = await app.queue.run_one()
    assert len(recorder.writes) == 1
    if code == 429:
        assert outcome.state == "retry_scheduled" and outcome.retry_after >= 9
    else:
        assert outcome.state == "blocked" and outcome.code == "reconciliation_required"


async def call(app, w, name, args, slot):
    return await app.catalog.execute(
        w, {"function": {"name": name, "arguments": pack(args)}}, slot, [name]
    )


async def test_t35_webhook_secret_does_not_enter_effects_or_tool_views(live_shape, scope):
    app, recorder = live_shape
    await app.store.write(lambda t: enqueue(t, scope, "scheduled", "one", "test"))
    w = await app.store.write(app.queue.claim)
    result = await call(app, w, "create_webhook", {"name": "synthetic"}, "1")
    assert result.verified and result.data["id"] == "88"
    listing = await call(app, w, "list_webhooks", {}, "2")
    assert listing.ok and recorder.hooks
    assert "private-sentinel" not in str((result, listing))
    for table in ("audit", "steps", "turns", "effects", "attempts"):
        assert "private-sentinel" not in str(await app.store.rows(f"SELECT * FROM {table}"))


async def test_t19_forum_real_request_schema_and_readback(live_shape, scope):
    app, recorder = live_shape
    scope = scope.model_copy(update={"channel": "12"})
    await app.store.write(lambda t: enqueue(t, scope, "scheduled", "one", "test"))
    w = await app.store.write(app.queue.claim)
    create = await call(
        app, w, "create_forum_channel", {"name": "discussion", "nsfw": True, "tags": ["help"]}, "1"
    )
    assert create.verified and create.data["nsfw"] is True and create.data["type"] == 15
    assert recorder.channels[-1]["available_tags"] == [{"name": "help"}]
    edit = await call(app, w, "edit_channel", {"channel_id": "30", "nsfw": False}, "2")
    assert edit.verified and edit.data["nsfw"] is False
    denied = await call(app, w, "edit_channel", {"channel_id": "111", "nsfw": False}, "3")
    assert denied.status == "blocked"
    assert len(recorder.writes) == 2


@pytest.mark.parametrize("drift", [False, True])
async def test_t16_t37_real_effective_overwrite_check(live_shape, scope, provider, drift):
    app, recorder = live_shape
    key = await app.cases.submit(scope, "7", "41", "petition", "mod")
    ref = (await app.store.rows("SELECT ref FROM case_events WHERE case_id=?", (key,)))[0]["ref"]
    provider.answers.append(
        {"decision": "approve", "reason": "meets criteria", "evidence_refs": [ref]}
    )
    assert (await app.queue.run_one()).code == "approved"
    if drift:
        recorder.channels[-1]["permission_overwrites"] = [
            {"id": "17", "allow": "2048", "deny": "0"}
        ]
    outcome = await app.queue.run_one()
    if drift:
        assert outcome.code == "overwrite_drift" and not recorder.writes
    else:
        assert outcome.code == "trial" and recorder.writes == [
            ("PUT", "/guilds/1/members/7/roles/17")
        ]


async def test_t39_unarmed_does_not_dispatch(live_shape, scope, direct, provider):
    app, recorder = live_shape
    app.effects.authorized.clear()
    await app.journal.accept(direct)
    provider.answers.append({"resolution": "answer", "message": "test"})
    assert (await app.queue.run_one()).code == "unarmed"
    assert not recorder.writes
    with pytest.raises(Blocked):
        await app.effects.transport.api.get(scope, "/channels/11/../../other/")


async def test_private_evidence_cannot_publish_guild_visible_metadata(live_shape, scope):
    app, recorder = live_shape
    await app.store.write(lambda t: enqueue(t, scope, "scheduled", "one", "fixture"))
    w = await app.store.write(app.queue.claim)
    result = await call(
        app, w, "create_forum_channel", {"name": "private text", "nsfw": False}, "1"
    )
    assert result.summary == "publication_denied" and not recorder.writes


async def test_publication_rechecks_live_audience_after_gateway_cache(live_shape, direct, provider):
    app, recorder = live_shape
    recorder.channel["permission_overwrites"] = []
    await app.journal.accept(direct)
    provider.answers.append({"resolution": "answer", "message": "must not send"})
    assert (await app.queue.run_one()).code == "audience_changed"
    assert not recorder.writes
