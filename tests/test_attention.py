import asyncio
import sqlite3

import pytest

from src.dga.domain import Blocked, Outcome, iso, unpack
from src.dga.providers import Reply
from src.dga.queue import enqueue


def decision(ref, action="OBSERVE", **kw):
    return {
        "schema_version": 1,
        "decision": action,
        "priority": "normal",
        "scope": {"guild_id": "1", "channel_id": "11"},
        "target_agent": "A",
        "event_ids": [ref],
        "reason": "synthetic evidence",
        "purpose": "review the discussion",
        **kw,
    }


def fragment(template, i, **kw):
    return template.model_copy(
        update={
            "source_key": str(i),
            "message_id": str(i),
            "text": f"part {i}",
            "direct": False,
            **kw,
        }
    )


async def test_t01_t02_quiet_mention_and_fragments(config, build, provider, clock, direct):
    config["limits"]["direct_window"] = 0.25
    app = await build()
    first = await app.journal.accept(direct)
    clock.advance(0.2)
    other = await app.journal.accept(fragment(direct, 32))
    await app.journal.accept(fragment(direct, 33, actor="8"))
    assert not await app.queue.run_one()
    clock.advance(0.06)
    provider.answers.append({"resolution": "abstain"})
    assert await app.queue.run_one() == Outcome("completed", "abstained")
    assert [r for r, _ in provider.inputs] == ["main"]
    row = (await app.store.rows("SELECT refs FROM tasks"))[0]
    assert unpack(row["refs"]) == [first, other]
    assert not await app.attention.run_one()


async def test_t02_freeze_claim_and_merge_unclaimed_only(app, clock, direct, provider):
    ref = await app.journal.accept(fragment(direct, 1))
    clock.advance(2)
    await app.journal.accept(fragment(direct, 2))
    provider.release.clear()
    provider.answers.append(decision(ref))
    evaluating = asyncio.create_task(app.attention.run_one())
    await asyncio.wait_for(provider.started.wait(), 2)
    later = await app.journal.accept(fragment(direct, 3))
    clock.advance(3)
    assert not await app.attention.run_one()
    provider.release.set()
    assert await evaluating == "OBSERVE"
    assert "part 2" in str(provider.inputs[0]) and "part 3" not in str(provider.inputs[0])
    provider.answers.append(decision(later, "WAKE"))
    assert await app.attention.run_one() == "WAKE"
    assert (await app.store.rows("SELECT count(*) AS n FROM tasks"))[0]["n"] == 1
    assert all(not req.tools for _, req in provider.inputs)


async def test_t03_t40_backpressure_and_feedback(config, build, clock, direct, provider, discord):
    config["limits"].update({"backlog": 7, "batch": 5})
    app = await build()
    refs = [await app.journal.accept(fragment(direct, i)) for i in range(1, 23)]
    await app.journal.accept(fragment(direct, 40, direct=True, own=True))
    counts = await app.store.rows("SELECT state,count(*) AS n FROM deliveries GROUP BY state")
    assert {r["state"]: r["n"] for r in counts} == {"covered": 1, "pending": 7, "shed": 15}
    provider.answers.extend([decision(refs[0], "IGNORE"), decision(refs[5])])
    assert await app.attention.run_one() == "IGNORE"
    clock.advance(2)
    assert await app.attention.run_one() == "OBSERVE"
    assert not await app.queue.run_one()
    assert not discord.sent


async def test_t04_t40_committed_wake_vs_bounded_reassessment(app, clock, direct, provider):
    ref = await app.journal.accept(fragment(direct, 1))
    clock.advance(2)
    for i in range(3):
        provider.answers.append(decision(ref, "DEFER", wake_after_seconds=20))
        assert await app.attention.run_one() == ("DEFER" if i < 2 else "deferral_budget")
        assert not await app.queue.run_one()
        clock.advance(20)
        await app.scheduler.tick()
    assert not await app.attention.run_one()
    assert len(await app.store.rows("SELECT id FROM wakeups")) == 2
    assert not await app.store.rows("SELECT id FROM tasks")


async def test_t06_invalid_decision_keeps_ordinary_and_direct_independent(
    app, clock, provider, direct
):
    ref = await app.journal.accept(fragment(direct, 10))
    clock.advance(2)
    provider.answers.extend(
        [
            Reply("{"),
            {"resolution": "abstain"},
            decision(ref, "WAKE", target_agent="B"),
            decision(ref),
        ]
    )
    assert await app.attention.run_one() == "invalid_decision"
    await app.journal.accept(direct)
    assert (await app.queue.run_one()).state == "completed"
    clock.advance(1)
    assert await app.attention.run_one() == "invalid_scope"
    clock.advance(2)
    assert await app.attention.run_one() == "OBSERVE"
    assert [r for r, _ in provider.inputs] == ["decision", "main", "decision", "decision"]
    assert len(await app.store.rows("SELECT id FROM tasks")) == 1


@pytest.mark.parametrize(
    "extra",
    [
        {"event_ids": ["invented"]},
        {"scope": {"guild_id": "2", "channel_id": "21"}},
        {"context_requirements": [{"kind": "policy", "ref": "guild:2"}]},
        {"wake_after_seconds": 1},
        {"shell": "no"},
        {"target_task_id": "foreign"},
    ],
)
async def test_t14_foreign_or_malformed_decision_never_executes(
    extra, app, clock, provider, direct
):
    ref = await app.journal.accept(fragment(direct, 1))
    clock.advance(2)
    provider.answers.append(decision(ref, "WAKE", **extra))
    assert await app.attention.run_one() in {"invalid_decision", "invalid_scope", "invalid_ref"}
    assert not await app.store.rows("SELECT * FROM tasks")
    assert not await app.store.rows("SELECT * FROM wakeups")


async def test_t28_decision_throttling(app, provider, direct, clock):
    ref = await app.journal.accept(fragment(direct, 101))
    clock.advance(2)
    provider.answers.extend([Blocked("provider_busy", 21), decision(ref)])
    assert await app.attention.run_one() == "provider_busy"
    clock.advance(20)
    assert not await app.attention.run_one()
    clock.advance(1)
    assert await app.attention.run_one() == "OBSERVE"


async def test_update_task_by_version_or_refuse(app, provider, direct, scope, clock):
    task = await app.store.write(lambda t: enqueue(t, scope, "scheduled", "test", "verify"))
    for i in range(2):
        ref = await app.journal.accept(fragment(direct, 200 + i))
        provider.answers.append(decision(ref, "UPDATE_TASK", target_task_id=task, target_version=1))
        clock.advance(2)
        assert await app.attention.run_one() == ("UPDATE_TASK" if i == 0 else "not_found")
    rows = await app.store.rows("SELECT refs FROM tasks")
    assert len(rows) == 1 and len(unpack(rows[0]["refs"])) == 1


async def test_t31_failure_between_route_and_disposition_rolls_back_and_recovers(
    app, provider, direct, clock
):
    ref = await app.journal.accept(fragment(direct, 1))
    clock.advance(2)
    await app.store.write(
        lambda t: t.run(
            """CREATE TEMP TRIGGER interrupt_decision BEFORE INSERT ON decisions
           BEGIN SELECT raise(ABORT, 'synthetic fault'); END"""
        )
    )
    provider.answers.extend([decision(ref, "WAKE"), decision(ref, "WAKE")])
    with pytest.raises(sqlite3.IntegrityError):
        await app.attention.run_one()
    assert not await app.store.rows("SELECT id FROM tasks")
    assert await app.store.rows("SELECT state FROM deliveries") == [{"state": "claimed"}]
    await app.store.write(lambda t: t.run("DROP TRIGGER interrupt_decision"))
    clock.advance(51)
    assert await app.attention.run_one() == "WAKE"
    assert len(await app.store.rows("SELECT * FROM tasks")) == 1
    assert len(await app.store.rows("SELECT * FROM decisions")) == 1
    assert await app.store.rows("SELECT state FROM deliveries") == [{"state": "covered"}]


async def test_t20_t33_dual_recipient_single_responder(app, scope, direct, provider, discord):
    secondary = scope.model_copy(update={"agent": "B"})
    primary = await app.journal.accept(direct)
    assert await app.journal.accept(direct.model_copy(update={"scope": secondary})) == primary
    assert len(await app.store.rows("SELECT * FROM events")) == 1
    assert len(await app.store.rows("SELECT * FROM deliveries")) == 2
    provider.answers.extend([{"resolution": "answer", "message": "test"}] * 2)
    assert (await app.queue.run_one()).state == "completed"
    assert (await app.queue.run_one()).code == "read_only"
    assert len(discord.sent) == 1
    await app.journal.accept(fragment(direct, 400, own=True, direct=True))
    assert not await app.queue.run_one()


async def test_t22_watches_expiry_cooldown_and_cancel(app, scope, direct, clock):
    await app.store.write(lambda t: enqueue(t, scope, "scheduled", "x", "watch"))
    work = await app.store.write(app.queue.claim)
    spec = app.catalog.tools["watch_event"]
    args = {
        "predicate": {"kind": "message.created", "message_id": None},
        "purpose": "test",
        "expires_at": iso(clock() + 30),
        "cooldown": 10,
    }
    first = await spec.invoke(work, args, "a")
    await app.journal.accept(fragment(direct, 4))
    await app.journal.accept(fragment(direct, 5))
    assert len(await app.store.rows("SELECT * FROM tasks WHERE kind='watch'")) == 1
    await app.catalog.tools["cancel_watch"].invoke(work, first.data, "b")
    await spec.invoke(work, args, "c")
    await app.store.write(lambda t: app.queue.finish(t, work, Outcome("completed", "done")))
    assert (await app.queue.run_one()).code == "watch_invalid"
    clock.advance(31)
    await app.journal.accept(fragment(direct, 6))
    assert not await app.queue.run_one()


async def test_t04_scheduled_through_model_call(app, direct, clock, provider):
    await app.journal.accept(direct)
    args = pack_for_due(clock)
    provider.answers.extend(
        [
            Reply(
                calls=(
                    {
                        "id": "w",
                        "type": "function",
                        "function": {"name": "schedule_wakeup", "arguments": args},
                    },
                )
            ),
            {"resolution": "abstain"},
            {"resolution": "abstain"},
        ]
    )
    await app.tick()
    clock.advance(180)
    await app.tick()
    assert len(provider.inputs) == 3
    assert all(role == "main" for role, _ in provider.inputs)
    assert await app.store.rows("SELECT state FROM wakeups") == [{"state": "fired"}]


def pack_for_due(clock):
    from src.dga.domain import pack

    return pack({"purpose": "follow up", "due_at": iso(clock() + 180)})
