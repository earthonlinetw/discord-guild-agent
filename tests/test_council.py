import pytest

from src.dga.domain import Blocked, Outcome, iso, pack
from src.dga.providers import Reply


@pytest.fixture
def electorate(config):
    g = config["guilds"]["1"]
    g["council"] = ["A", "B", "C"]
    g["quorum"] = 2
    g["tools"] = ["propose_policy", "enact_policy"]
    g["channels"]["11"]["operations"] = True
    g["roles"] = {
        "mod": {"role_id": "17", "permission_ceiling": 0, "eligibility": "provide a plan"}
    }


def vote(choice):
    return {"option": choice, "reason": "Independent first ballot"}


async def open_proposal(app, direct, **kw):
    ref = await app.journal.accept(direct)
    work = await app.store.write(app.queue.claim)
    result = await app.council.propose(
        work, {"purpose": "test", "event_refs": [ref], "seconds": 10, **kw}, "slot"
    )
    await app.store.write(lambda t: app.queue.finish(t, work, Outcome("waiting", "council")))
    return result.data["proposal_id"]


@pytest.mark.parametrize(
    "votes,expected",
    [
        ([Reply("do not approve"), TimeoutError(), TimeoutError()], "no_quorum"),
        ([vote("approve"), vote("deny"), vote("abstain")], "tie"),
        ([vote("approve"), vote("abstain"), vote("abstain")], "no_majority"),
        ([vote("abstain")] * 3, "abstained"),
        ([vote("approve"), vote("approve"), vote("deny")], "approved"),
        ([vote("deny"), vote("deny"), vote("approve")], "denied"),
    ],
)
async def test_t21_t38_exact_ballots(electorate, build, direct, provider, discord, votes, expected):
    app = await build()
    pid = await open_proposal(app, direct)
    provider.answers.extend(votes)
    assert (await app.queue.run_one()).code == expected
    result = await app.store.rows("SELECT state,resumed FROM proposals WHERE id=?", (pid,))
    assert result == [{"state": expected, "resumed": 1}]
    counted = await app.store.rows("SELECT choice FROM votes WHERE proposal=?", (pid,))
    assert len(counted) == 3 and not discord.sent
    if expected == "no_quorum":
        # A shared endpoint may suppress the third call during provider backoff.
        assert sorted(r["choice"] for r in counted) == ["invalid", "unavailable", "unavailable"]
        provider.answers.clear()
    else:
        assert len(provider.inputs) == 3
    for role, req in provider.inputs:
        assert (
            role == "council"
            and not req.tools
            and "Independent first ballot" not in str(req.messages)
        )
    provider.answers.append({"resolution": "abstain"})
    assert (await app.queue.run_one()).code == "abstained"
    assert expected in str(provider.inputs[-1][1].messages)


async def test_t21_frozen_deadline_late_and_duplicate_votes(electorate, build, direct, clock):
    app = await build()
    key = await open_proposal(app, direct)
    voter = await app.store.write(app.queue.claim)

    async def cast(person):
        return await app.store.write(
            lambda t: app.council.cast(t, voter, person, "approve", "reason")
        )

    assert await cast("A")
    assert not await cast("A")
    clock.advance(11)
    assert not await cast("B")
    assert await app.scheduler.tick() == 1
    assert not await cast("C")
    assert await app.store.rows("SELECT state FROM proposals WHERE id=?", (key,)) == [
        {"state": "expired"}
    ]


async def test_delegation_and_no_recursive_vote(electorate, build, direct, provider):
    app = await build()
    await open_proposal(app, direct, agent="B")
    provider.answers.append(vote("approve"))
    assert (await app.queue.run_one()).code == "approved"
    assert len(provider.inputs) == 1 and provider.inputs[0][1].scope.agent == "B"
    work = await app.store.write(app.queue.claim)
    with pytest.raises(Blocked, match="consultation_budget"):
        await app.council.propose(work, {}, "another")


async def test_policy_vote_is_not_automatic_execution(electorate, build, direct, provider, scope):
    app = await build()
    pid = await open_proposal(
        app,
        direct,
        name="discussion",
        rule="Cite decisions.",
        expected_version=0,
        review_seconds=86400,
    )
    provider.answers.extend([vote("approve")] * 3)
    await app.queue.run_one()
    assert not await app.store.rows("SELECT * FROM policies")
    work = await app.store.write(app.queue.claim)
    assert (await app.council.enact(work, {"proposal_id": pid}, "step")).verified
    assert (
        await app.council.enact(work, {"proposal_id": pid}, "again")
    ).status == "already_satisfied"
    assert len(await app.store.rows("SELECT * FROM policies WHERE state='effective'")) == 1
    assert len(await app.store.rows("SELECT * FROM wakeups WHERE state='scheduled'")) == 1
    assert app.settings.guild(scope).policy_version == 1


async def test_council_in_private_application(electorate, build, scope, provider, discord):
    app = await build()
    cid = await app.cases.submit(scope, "7", "805", "answer", "mod")
    ref = (await app.store.rows("SELECT ref FROM case_events"))[0]["ref"]
    provider.answers.extend(
        [
            {"decision": "consult", "evidence_refs": [ref], "reason": "Request review"},
            *([vote("approve")] * 3),
            {"decision": "deny", "evidence_refs": [ref], "reason": "Final decision"},
        ]
    )
    assert (await app.queue.run_one()).state == "waiting"
    assert (await app.queue.run_one()).code == "approved"
    assert (await app.queue.run_one()).code == "denied"
    assert not discord.sent
    status = await app.cases.status(scope, "7", cid)
    assert "Independent first ballot" not in pack(status)


async def test_request_council_real_callback(electorate, build, direct, clock, provider):
    app = await build()
    ref = await app.journal.accept(direct.model_copy(update={"direct": False}))
    clock.advance(2)
    provider.answers.append(
        {
            "schema_version": 1,
            "decision": "REQUEST_COUNCIL",
            "priority": "normal",
            "scope": {"guild_id": "1", "channel_id": "11"},
            "target_agent": "A",
            "event_ids": [ref],
            "reason": "issue",
            "purpose": "Discuss a rule",
        }
    )
    assert await app.attention.run_one() == "REQUEST_COUNCIL"
    provider.answers.extend(
        [
            Reply(
                calls=(
                    {
                        "type": "function",
                        "id": "1",
                        "function": {
                            "name": "start_council",
                            "arguments": pack({"purpose": "advice", "event_refs": [ref]}),
                        },
                    },
                )
            ),
            *([vote("deny")] * 3),
            {"resolution": "abstain"},
        ]
    )
    assert (await app.queue.run_one()).state == "waiting"
    assert (await app.queue.run_one()).code == "denied"
    assert (await app.queue.run_one()).code == "abstained"
    assert not await app.queue.run_one()


async def test_objectives_coalesce_and_expire(config, clock, build, provider):
    config["guilds"]["1"]["objectives"] = [
        {
            "key": "review",
            "channel_id": "11",
            "purpose": "Read pending commitments",
            "every_seconds": 60,
            "expires_at": iso(clock() + 660),
            "occurrences": 2,
        }
    ]
    app = await build()
    provider.answers.extend([{"resolution": "abstain"}] * 2)
    await app.tick()
    clock.advance(300)
    await app.tick()
    clock.advance(100)
    await app.tick()
    assert len(provider.inputs) == 2
