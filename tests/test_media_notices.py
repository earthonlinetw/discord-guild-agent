from base64 import b64decode

import pytest

from src.dga.domain import Blocked, pack
from src.dga.tools.media import validate_image

TINY = b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


async def test_vision_is_separate_and_never_stores_source(
    config, build, discord, direct, scope, provider
):
    config["guilds"]["1"]["channels"]["11"]["attachments"] = True
    config["guilds"]["1"]["tools"] = ["analyze_image", "create_emoji"]
    config["models"]["vision"] = {"name": "configured-vision"}
    app = await build()
    await app.journal.accept(direct.model_copy(update={"attachments": ["81"]}))
    work = await app.store.write(app.queue.claim)
    discord.attachments[scope.key, "31", "81"] = ("image.png", "image/png", TINY)
    provider.answers.append({"description": "one-pixel test fixture"})
    args = {"message_id": "31", "attachment_id": "81"}
    fn = {"name": "analyze_image", "arguments": pack(args)}
    result = await app.catalog.execute(work, {"function": fn}, "1", ["analyze_image"])
    assert result.ok and provider.inputs[0][0] == "vision"
    assert not provider.inputs[0][1].tools
    assert "base64" not in str(result.view())
    assert "base64" not in str(await app.store.rows("SELECT metrics FROM steps"))
    fn = {"name": "create_emoji", "arguments": pack({**args, "name": "tiny"})}
    denied = await app.catalog.execute(work, {"function": fn}, "2", ["create_emoji"])
    assert denied.summary == "asset_not_approved"
    with pytest.raises(Blocked):
        validate_image(TINY, "image/png", emoji=True)
    with pytest.raises(Blocked):
        validate_image(b"not an image", "image/png")


@pytest.mark.parametrize("opt_in", [False, True])
async def test_receipt_is_one_time_and_consent_bound(
    config, build, scope, provider, discord, opt_in
):
    config["guilds"]["1"]["tools"] = ["send_dm"]
    app = await build()
    task = await app.interactions.petition(scope, "7", "145", "question", notify=opt_in)
    provider.answers.append({"resolution": "answer", "message": "private answer"})
    assert (await app.queue.run_one()).state == "completed"
    assert "private answer" in await app.interactions.status(scope, "7", task)
    assert all("send_dm" not in schema for schema in provider.inputs[0][1].tools)
    if opt_in:
        assert (await app.queue.run_one()).code == "delivered"
        assert [a.kind for _, a, _ in discord.sent] == ["open_dm", "send_dm"]
        assert all(a.params["recipient"] == "7" for _, a, _ in discord.sent)
        assert "private answer" not in str(discord.sent)
    else:
        assert not discord.sent
    assert not await app.queue.run_one()


async def test_expired_consent_never_sends(config, build, clock, scope, provider, discord):
    config["guilds"]["1"]["tools"] = ["send_dm"]
    app = await build()
    await app.interactions.petition(scope, "7", "145", "question", notify=True)
    provider.answers.append({"resolution": "answer", "message": "done"})
    await app.queue.run_one()
    clock.advance(3601)
    assert (await app.queue.run_one()).code == "deadline"
    assert not discord.sent
