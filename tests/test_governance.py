import asyncio

import pytest
from pydantic import ValidationError

from src.dga.config import Settings
from src.dga.domain import Blocked, Outcome

DAY = 86400


@pytest.fixture
def terms(config):
    config["guilds"]["1"]["roles"] = {
        "moderator": {
            "role_id": "17",
            "eligibility": "Answer the published trial questions.",
            "permission_ceiling": 4,
            "review_seconds": 7 * DAY,
        },
    }


async def rule(app, provider, case_id, action, **options):
    refs = await app.store.rows(
        "SELECT ref FROM case_events WHERE case_id=? AND ref IS NOT NULL", (case_id,)
    )
    provider.answers.append(
        {
            "decision": action,
            "evidence_refs": [refs[-1]["ref"]],
            "reason": "internal deliberation",
            **options,
        }
    )
    return await app.queue.run_one()


async def approved(app, scope, provider):
    key = await app.cases.submit(scope, "7", "41", "ordinary member", "moderator")
    assert await rule(app, provider, key, "approve") == Outcome("completed", "approved")
    return key


async def test_t15_private_application_and_correction(terms, build, provider, scope, discord):
    app = await build()
    key = await app.cases.submit(scope, "7", "41", "first answer", "moderator")
    assert key == await app.cases.submit(scope, "7", "41", "first answer", "moderator")
    assert key == await app.cases.submit(scope, "7", "42", "ignored duplicate", "moderator")
    assert len(await app.store.rows("SELECT * FROM tasks")) == 1
    assert (
        await rule(app, provider, key, "request_info", question="Where can you help?")
    ).code == "needs_information"
    status = await app.cases.status(scope, "7", key)
    assert status["question"] == "Where can you help?"
    assert "internal deliberation" not in str(status)
    for actor in ["8", "99"]:
        with pytest.raises(Blocked, match="not_found"):
            await app.cases.status(scope, actor, key)
    with pytest.raises(Blocked):
        await app.cases.amend(scope.model_copy(update={"channel": "12"}), "7", key, "43", "answer")
    await app.cases.amend(scope, "7", key, "43", "answer")
    assert (await rule(app, provider, key, "deny")).code == "denied"
    assert not await app.queue.run_one() and not discord.sent
    assert all(role == "main" and not req.tools for role, req in provider.inputs)
    await app.cases.amend(scope, "7", key, "44", "appeal")
    assert (await rule(app, provider, key, "approve")).code == "approved"
    await app.cases.amend(scope, "7", key, "45")
    assert (await app.queue.run_one()).code == "stale_case"
    assert not discord.sent


async def test_reports_never_grant(terms, build, scope, provider, discord):
    app = await build()
    report = await app.cases.submit(scope, "7", "40", "report an event")
    assert (await rule(app, provider, report, "approve")).code == "invalid_ruling"
    assert not discord.sent


async def test_t16_verified_trial_silent_review_and_revoke(
    terms, build, scope, provider, clock, discord
):
    app = await build()
    key = await approved(app, scope, provider)
    assert (await app.queue.run_one()).code == "trial"
    status = await app.cases.status(scope, "7", key)
    assert status["execution"] == "verified" and status["review_at"] == clock() + 7 * DAY
    assert len(discord.memberships) == 1
    clock.advance(7 * DAY - 1)
    assert not await app.scheduler.tick()
    clock.advance(1)
    assert await app.scheduler.tick() == 1
    assert (await rule(app, provider, key, "retain")).code == "retained"
    clock.advance(7 * DAY)
    await app.scheduler.tick()
    assert (await rule(app, provider, key, "revoke")).code == "revoking"
    assert (await app.queue.run_one()).code == "revoked"
    assert not discord.memberships
    assert [a.params["present"] for _, a, _ in discord.sent] == [True, False]
    assert not await app.scheduler.tick()


async def test_t05_t37_crash_after_remote_grant_before_confirmation(
    terms, build, scope, provider, clock, discord, monkeypatch
):
    app = await build()
    key = await approved(app, scope, provider)
    inspect = discord.inspect

    async def interrupted(s, action, op, receipt):
        if receipt:
            raise asyncio.CancelledError
        return await inspect(s, action, op, receipt)

    monkeypatch.setattr(discord, "inspect", interrupted)
    with pytest.raises(asyncio.CancelledError):
        await app.queue.run_one()
    assert len(discord.memberships) == 1
    assert (await app.store.rows("SELECT state FROM effects"))[0]["state"] == "dispatching"
    await app.close()
    clock.advance(20)
    restarted = await build()
    monkeypatch.setattr(discord, "inspect", inspect)
    assert await restarted.queue.run_one() == Outcome("completed", "trial")
    assert len(discord.sent) == 1
    assert len(await restarted.store.rows("SELECT * FROM wakeups WHERE state='scheduled'")) == 1
    clock.advance(7 * DAY)
    await asyncio.gather(restarted.scheduler.tick(), restarted.scheduler.tick())
    assert (await rule(restarted, provider, key, "retain")).code == "retained"
    assert not await restarted.queue.run_one()
    assert len(discord.sent) == 1


@pytest.mark.parametrize("condition", ["hierarchy", "overwrites", "elevation", "administrator"])
async def test_t17_t37_revalidate_live_capabilities(
    terms, build, provider, discord, scope, condition
):
    app = await build()
    with pytest.raises(Blocked, match="role_not_allowed"):
        await app.cases.submit(scope, "7", "21", "please", "owner")
    key = await approved(app, scope, provider)
    if condition == "hierarchy":
        discord.hierarchy = False
    elif condition == "overwrites":
        discord.safe_overwrites = False
    else:
        discord.permissions["17"] = 8 if condition == "administrator" else 32
    assert (await app.queue.run_one()).state == "blocked"
    state = await app.cases.status(scope, "7", key)
    assert state["execution"] == "blocked"
    assert not discord.sent


def test_protected_role_never_assignable(terms, config):
    config["guilds"]["1"]["protected_roles"] = ["17"]
    with pytest.raises(ValidationError):
        Settings.model_validate(config)


@pytest.mark.parametrize("preexisting", [True, False])
async def test_t37_no_automatic_revocation_of_unattributed_grant(
    terms, build, provider, scope, discord, clock, preexisting
):
    app = await build()
    if preexisting:
        discord.memberships["1", "7", "17"] = "outside"
    else:
        discord.ambiguous = True
        discord.timeout_after = True
    key = await approved(app, scope, provider)
    assert (await app.queue.run_one()).code == "trial"
    clock.advance(7 * DAY)
    await app.scheduler.tick()
    assert (await rule(app, provider, key, "revoke")).code == "not_agent_grant"
    assert len(discord.memberships) == 1
    assert len(discord.sent) == (0 if preexisting else 1)


async def test_external_removal_is_not_regranted(terms, build, provider, scope, discord, clock):
    app = await build()
    await approved(app, scope, provider)
    await app.queue.run_one()
    discord.memberships.clear()
    clock.advance(7 * DAY)
    await app.scheduler.tick()
    assert (await app.queue.run_one()).code == "external_absence"
    assert not discord.memberships and len(discord.sent) == 1


async def test_withdraw_during_grant_requires_reconciliation(
    terms, build, provider, scope, discord
):
    app = await build()
    key = await approved(app, scope, provider)
    discord.release.clear()
    run = asyncio.create_task(app.queue.run_one())
    await asyncio.wait_for(discord.started.wait(), 2)
    await app.cases.amend(scope, "7", key, "44")
    discord.release.set()
    assert (await run).code == "stale_case"
    assert (await app.queue.run_one()).code == "conflict"
    status = await app.cases.status(scope, "7", key)
    assert status["phase"] == "withdrawn" and status["execution"] == "conflict"
    assert len(discord.sent) == 1


async def test_t37_policy_drift_on_restart(terms, build, config, provider, scope, discord):
    app = await build()
    await approved(app, scope, provider)
    await app.close()
    config["guilds"]["1"]["roles"]["moderator"]["permission_ceiling"] = 8
    restarted = await build()
    assert (await restarted.queue.run_one()).code == "mandate_changed"
    assert not discord.sent
