"""Fault injection at the public composition boundary and at local transaction boundaries."""

import asyncio
import sqlite3
from unittest.mock import AsyncMock

import pytest

from src.dga.domain import Blocked, Outcome, Scope, unpack
from src.dga.effects import Rejected
from src.dga.providers import Reply
from src.dga.queue import enqueue, guard
from src.dga.scheduler import cancel, schedule
from src.dga.store import Store, apply_migration

ANSWER = {"resolution": "answer", "message": "好的"}


async def test_t36_ack_before_commit_private_only(app, scope, provider, discord, clock):
    channel = AsyncMock()

    async def submit():
        channel.defer_private.assert_awaited_once()
        return await app.interactions.petition(scope, "7", "12", "private text")

    await app.interactions.handle(channel, submit)
    task = channel.finish_private.await_args.args[0]
    assert await app.interactions.petition(scope, "7", "12", "private text") == task
    clock.advance(16 * 60)  # The interaction webhook is no longer a delivery option.
    provider.answers.append(ANSWER)
    assert await app.queue.run_one() == Outcome("completed", "answer")
    assert "好的" in await app.interactions.status(scope, "7", task)
    for wrong, guild, actor in (("12", "1", "7"), ("21", "2", "7"), ("11", "1", "8")):
        other = Scope(guild=guild, channel=wrong, agent="A")
        with pytest.raises(Blocked, match="not_found"):
            await app.interactions.status(other, actor, task)
    assert not discord.sent
    await app.interactions.handle(channel, AsyncMock(side_effect=RuntimeError("sensitive")))
    assert "無法" in channel.finish_private.await_args.args[0]


async def test_t31_callback_rollback_and_redelivery(app, direct):
    def fail(*args):
        raise RuntimeError

    app.journal.listeners.append(fail)
    with pytest.raises(RuntimeError):
        await app.journal.accept(direct)
    assert not await app.store.rows("SELECT * FROM events")
    app.journal.listeners.clear()
    ids = await asyncio.gather(*(app.journal.accept(direct) for _ in range(4)))
    assert len(set(ids)) == 1
    assert len(await app.store.rows("SELECT id FROM tasks")) == 1


async def test_t05_restart_reclaims_stale_lease_and_fires_once(
    build, clock, scope, direct, provider, discord
):
    a = await build()
    await a.journal.accept(direct)
    stale = await a.store.write(a.queue.claim)
    await a.store.write(
        lambda t: schedule(t, scope, "wake", "one", clock() + 4, "check pending matter")
    )
    await a.close()
    clock.advance(13)
    b = await build()
    await asyncio.gather(b.scheduler.tick(), b.scheduler.tick())
    assert len(await b.store.rows("SELECT id FROM tasks")) == 2
    provider.answers.extend([ANSWER, {"resolution": "abstain"}])
    assert (await b.queue.run_one()).state == "completed"
    assert (await b.queue.run_one()).state == "completed"
    assert not await b.queue.run_one()
    assert len(discord.sent) == 1
    with pytest.raises(Blocked, match="lease_lost"):
        await b.store.read(lambda t: guard(t, stale))
    assert await b.store.rows("SELECT id FROM runs WHERE state='interrupted'")


async def test_t08_same_session_not_claimed_twice(app, scope, provider):
    for n in range(2):
        await app.store.write(lambda tx, i=n: enqueue(tx, scope, "scheduled", str(i), "go"))
    provider.release.clear()
    provider.answers.extend([ANSWER, ANSWER])
    first = asyncio.create_task(app.queue.run_one())
    await asyncio.wait_for(provider.started.wait(), 2)
    assert await app.queue.run_one() is None
    provider.release.set()
    assert (await first).state == "completed"
    assert (await app.queue.run_one()).state == "completed"


async def test_t07_unrelated_sessions_parallel(app, provider, discord, direct):
    other = Scope(guild="2", channel="21", agent="A")
    await app.journal.accept(direct)
    await app.journal.accept(direct.model_copy(update={"scope": other, "text": "unrelated"}))
    provider.answers.extend([ANSWER, ANSWER])
    await asyncio.gather(app.queue.run_one(), app.queue.run_one())
    assert {s.guild for s, _, _ in discord.sent} == {"1", "2"}
    for _, req in provider.inputs:
        assert ("unrelated" in str(req.messages)) == (req.scope == other)


async def test_t11_timeout_is_not_a_new_send(app, provider, discord, direct):
    discord.timeout_after = True
    await app.journal.accept(direct)
    provider.answers.append(ANSWER)
    assert (await app.queue.run_one()).state == "completed"
    assert len(discord.sent) == 1
    assert discord.sent[0][1].params["message_id"] == "31"
    assert (await app.store.rows("SELECT state FROM effects")) == [{"state": "verified"}]


async def test_t11_unknown_blocks_until_readback(app, provider, discord, direct, scope):
    discord.timeout_after = discord.ambiguous = True
    await app.journal.accept(direct)
    provider.answers.append(ANSWER)
    assert (await app.queue.run_one()).state == "blocked"
    task = (await app.store.rows("SELECT id FROM tasks"))[0]["id"]
    for ambiguous in [True, False]:
        discord.ambiguous = ambiguous
        await app.queue.manage(scope, task, "resume")
        assert (await app.queue.run_one()).state == ("blocked" if ambiguous else "completed")
    assert len(discord.sent) == len(provider.inputs) == 1


async def test_t18_stop_persists_and_fences_model(build, scope, direct, provider, discord):
    app = await build()
    await app.journal.accept(direct)
    provider.release.clear()
    provider.answers.append(ANSWER)
    run = asyncio.create_task(app.queue.run_one())
    await asyncio.wait_for(provider.started.wait(), 2)
    await app.queue.control("*", True)
    provider.release.set()
    assert (await run).code == "stopped"
    assert not discord.sent
    await app.close()
    b = await build()
    await b.store.write(lambda t: enqueue(t, scope, "scheduled", "next", "test"))
    assert not await b.queue.run_one()
    await b.queue.control("*", False)
    provider.answers.append(ANSWER)
    assert (await b.queue.run_one()).state == "completed"


async def test_t39_stop_during_handoff_tracks_outcome(app, direct, provider, discord):
    await app.journal.accept(direct)
    provider.answers.append(ANSWER)
    discord.release.clear()
    run = asyncio.create_task(app.queue.run_one())
    await asyncio.wait_for(discord.started.wait(), 2)
    await asyncio.wait_for(app.queue.control("1", True), 2)
    discord.release.set()
    await run
    assert await app.store.rows("SELECT state FROM effects") == [{"state": "verified"}]


async def test_t28_retry_after(app, direct, provider, discord, clock):
    discord.failures.append(Rejected("throttled", 17))
    await app.journal.accept(direct)
    provider.answers.append(ANSWER)
    assert (await app.queue.run_one()).state == "retry_scheduled"
    clock.advance(16)
    assert not await app.queue.run_one()
    clock.advance(1)
    assert (await app.queue.run_one()).state == "completed"
    assert len({op for _, _, op in discord.sent}) == 1
    assert len(provider.inputs) == 1


async def test_t32_no_false_completion(app, scope, provider):
    for kind, code in (
        ("missing", "missing_handler"),
        ("direct", "missing_evidence"),
        ("scheduled", "empty_model_output"),
    ):
        provider.answers.append(Reply())
        await app.store.write(lambda t, k=kind: enqueue(t, scope, k, k, "go"))
        assert await app.queue.run_one() == Outcome("blocked", code)


async def test_t12_t10_round_limit_and_bad_calls(config, build, direct, provider):
    config["limits"]["rounds"] = 1
    app = await build()
    await app.journal.accept(direct)
    calls = tuple(
        {"id": str(i), "function": {"name": n, "arguments": a}, "type": "function"}
        for i, (n, a) in enumerate([("show_task", "{"), ("untrusted", "{}")])
    )
    provider.answers.append(Reply(calls=calls))
    assert (await app.queue.run_one()).code == "round_budget"
    row = (await app.store.rows("SELECT * FROM turns"))[0]
    assert row["done"]
    results = unpack(row["results"])
    assert [r["tool_call_id"] for r in results] == ["0", "1"]
    assert [unpack(r["content"])["summary"] for r in results] == [
        "invalid_arguments",
        "unknown_tool",
    ]


async def test_t22_cancel_timer_and_pause_task(app, clock, scope):
    timer = await app.store.write(
        lambda t: schedule(t, scope, "wake", "unique", clock() + 5, "test")
    )
    await app.store.write(lambda t: cancel(t, scope, timer))
    clock.advance(6)
    assert not await app.scheduler.tick()
    task = await app.store.write(lambda t: enqueue(t, scope, "direct", "x", "go", owner="7"))
    with pytest.raises(Blocked, match="not_found"):
        await app.queue.manage(scope, task, "cancel", owner="8")
    await app.queue.manage(scope, task, "pause", owner="7")
    assert not await app.queue.run_one()
    await app.queue.manage(scope, task, "cancel", owner="7")
    with pytest.raises(Blocked):
        await app.queue.manage(scope, task, "resume")


async def test_t42_migrations_rollback_and_mode_isolation(tmp_path):
    db = Store(tmp_path / "new.db")
    await db.open(create=True)
    await db.close()
    conn = sqlite3.connect(tmp_path / "new.db", isolation_level=None)
    try:
        with pytest.raises(sqlite3.OperationalError):
            apply_migration(conn, "bad", "CREATE TABLE ghost(a); INSERT INTO absent VALUES (1);")
        assert not conn.execute("SELECT 1 FROM sqlite_master WHERE name='ghost'").fetchone()
        assert not conn.execute("SELECT 1 FROM dga_migrations WHERE version='bad'").fetchone()
    finally:
        conn.close()
    db = Store(tmp_path / "new.db")
    with pytest.raises(Blocked, match="database_mode_mismatch"):
        await db.open(mode="live")
    await db.close()
