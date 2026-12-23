import asyncio

import pytest

from src.dga.domain import Blocked, Event, Outcome, Result, unpack
from src.dga.providers import Reply
from src.dga.queue import enqueue
from src.dga.tools.catalog import Empty, Spec


async def test_t34_deletion_blocks_derived_reply_and_late_redelivery(
    app, direct, provider, discord, scope
):
    early = direct.model_copy(
        update={"direct": False, "source_key": "30", "message_id": "30", "text": "later revoked"}
    )
    await app.journal.accept(early)
    await app.journal.accept(direct)
    provider.answers.append({"resolution": "answer", "message": "must not be sent"})
    provider.release.clear()
    run = asyncio.create_task(app.queue.run_one())
    await asyncio.wait_for(provider.started.wait(), 2)
    assert "later revoked" in str(provider.inputs[0])
    await app.journal.accept(
        Event(scope=scope, kind="message.deleted", source_key="30", message_id="30")
    )
    provider.release.set()
    assert (await run).code == "evidence_revoked"
    assert not discord.sent
    assert await app.journal.accept(early) is None


async def test_t34_channel_permission_change_retracts_export(
    config, tmp_path, build, direct, scope
):
    config["files"] = {"root": str(tmp_path / "files"), "enabled": True}
    app = await build()
    await app.journal.observe("1", "11", "channel", {"overwrites": {"1": [0, 1024]}})
    await app.journal.accept(direct)
    w = await app.store.write(app.queue.claim)
    file = await app.artifacts.save(w, "one", "session", "sample.md", "md", b"synthetic")
    export = await app.artifacts.export(w, file.data, "export")
    assert (await app.artifacts.download(scope, export.data["export_id"]))[1] == b"synthetic"
    await app.journal.observe("1", "11", "channel", {"overwrites": {"1": [0, 0]}})
    with pytest.raises(Blocked, match="not_found"):
        await app.artifacts.download(scope, export.data["export_id"])


async def test_large_result_is_retrievable_only_by_owner_task(app, provider, direct, scope):
    async def large(work, args, slot):
        return Result("success", "large", {"text": "Z" * 12000})

    app.catalog.add(Spec("fixture", "core", "fixture", Empty, large, core=True))
    await app.journal.accept(direct)
    provider.answers.append(
        Reply(
            calls=(
                {"type": "function", "id": "a", "function": {"name": "fixture", "arguments": "{}"}},
            )
        )
    )
    work = await app.store.write(app.queue.claim)
    with pytest.raises(Blocked, match="fixture_exhausted"):
        await app.runtime.run(work)
    ref = (await app.store.rows("SELECT id FROM tool_outputs"))[0]["id"]
    last = provider.inputs[-1][1].payload()["messages"][-1]
    assert unpack(last["content"])["ref"] == ref
    args = {"ref": ref, "offset": 100, "limit": 150}
    output = await app.catalog.retrieve(work, args, "retrieve")
    assert output.data["text"] == "Z" * 150
    await app.store.write(lambda t: app.queue.finish(t, work, Outcome("blocked", "test")))
    await app.store.write(lambda t: enqueue(t, scope, "scheduled", "other", "unrelated"))
    other = await app.store.write(app.queue.claim)
    with pytest.raises(Blocked):
        await app.catalog.retrieve(other, args, "retrieve")


async def test_recent_verified_reply_is_scoped_and_retractable(app, direct, provider):
    await app.journal.accept(direct)
    provider.answers.append({"resolution": "answer", "message": "first-response-marker"})
    await app.queue.run_one()
    for i in (32, 33):
        if i == 33:
            await app.journal.accept(
                direct.model_copy(update={"kind": "message.deleted", "direct": False})
            )
        await app.journal.accept(
            direct.model_copy(update={"source_key": str(i), "message_id": str(i)})
        )
        provider.answers.append({"resolution": "abstain"})
        await app.queue.run_one()
        assert ("first-response-marker" in str(provider.inputs[-1][1].messages)) == (i == 32)


async def test_invalid_final_can_be_reconsidered_after_resume(app, provider, scope, direct):
    await app.journal.accept(direct)
    provider.answers.extend([Reply("not a resolution"), {"resolution": "decline", "message": "No"}])
    assert (await app.queue.run_one()).code == "invalid_resolution"
    task_id = (await app.store.rows("SELECT id FROM tasks"))[0]["id"]
    await app.queue.manage(scope, task_id, "resume")
    assert (await app.queue.run_one()).code == "decline"
    assert len(provider.inputs) == 2
