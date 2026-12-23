import json
from dataclasses import FrozenInstanceError

import httpx
import pytest

from src.dga.config import Model, Settings
from src.dga.context import Block, compile_request
from src.dga.domain import Blocked, Outcome, pack
from src.dga.memory import lookup
from src.dga.providers import ChatCompletions, Models, Reply


def group(scope, seq):
    calls = [
        {"id": f"{seq}_{i}", "function": {"name": "read", "arguments": pack({"q": "字" * 30})}}
        for i in range(5)
    ]
    response = {"role": "assistant", "content": "", "tool_calls": calls}
    results = [{"role": "tool", "tool_call_id": c["id"], "content": "evidence" * 12} for c in calls]
    return Block.turn(scope, seq, response, results)


def test_t13_compaction_is_atomic_and_budgeted(scope):
    model = Model(name="example", window=4300, output=512)
    goal = Block.evidence(scope, "goal", "task", {"pending": "review"}, 200, True)
    history = [group(scope, i) for i in range(10)]
    req = compile_request(
        scope,
        model,
        "constraints",
        [goal, *history],
        [{"name": "schema", "description": "x" * 500}],
    )
    assert req.included == ("goal:task", "turn:9")
    assert len(req.omitted) == 9
    payload = req.payload()
    assert len(pack(payload).encode()) <= req.estimate <= model.window - model.output
    assert [m["role"] for m in payload["messages"]] == [
        "system",
        "user",
        "assistant",
        *(["tool"] * 5),
    ]
    with pytest.raises(FrozenInstanceError):
        req.messages = ()
    with pytest.raises(Blocked, match="schema_budget"):
        compile_request(scope, model, "x", [goal], [{"description": "x" * 6000}])
    with pytest.raises(Blocked, match="scope_mismatch"):
        compile_request(scope.model_copy(update={"channel": "12"}), model, "x", [goal])
    with pytest.raises(Blocked, match="incomplete_exchange"):
        Block.turn(scope, 1, {"role": "assistant", "tool_calls": [{"id": "x"}]}, [])


async def test_mid_run_compaction_does_not_lose_plan(config, build, provider, direct):
    config["models"]["main"].update(window=14000, output=1024)
    config["limits"].update(soft_ratio=0.55, rounds=14, tokens=200000)
    app = await build()
    await app.journal.accept(direct)
    for i in range(11):
        args = {"steps": ["verify dependencies"], "success": "verified"} if not i else {}
        fn = "record_plan" if not i else "show_task"
        provider.answers.append(
            Reply(
                calls=(
                    {
                        "id": f"call{i}",
                        "type": "function",
                        "function": {"name": fn, "arguments": pack(args)},
                    },
                )
            )
        )
    provider.answers.append({"resolution": "abstain"})
    assert (await app.queue.run_one()).code == "abstained"
    req = provider.inputs[-1][1]
    assert req.omitted and "verify dependencies" in str(req.messages)
    assert req.payload()["messages"][-1]["tool_call_id"] == "call10"
    assert (await app.store.rows("SELECT compactions FROM runs"))[0]["compactions"] > 0


async def test_t34_not_other_channel_or_revoked_evidence(app, provider, scope, direct):
    ref = await app.journal.accept(direct)
    work = await app.store.write(app.queue.claim)
    await app.memory.store_note(
        work,
        {"category": "fact", "key": "例會時間", "value": "private-canary", "event_refs": [ref]},
        "1",
    )
    found = await app.store.read(lambda t: lookup(t, scope, "例會"))
    assert len(found) == 1
    await app.store.write(lambda t: app.queue.finish(t, work, Outcome("completed", "answered")))
    other = scope.model_copy(update={"channel": "12"})
    await app.journal.accept(direct.model_copy(update={"scope": other, "text": "例會"}))
    provider.answers.append({"resolution": "abstain"})
    await app.queue.run_one()
    assert "private-canary" not in str(provider.inputs)
    await app.store.write(lambda t: t.run("UPDATE deliveries SET revoked=1 WHERE event=?", (ref,)))
    assert not await app.store.read(lambda t: lookup(t, scope, "例會"))


async def test_provider_contract(scope):
    seen = []

    def handle(request):
        seen.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "model": "reported-version",
                "choices": [
                    {
                        "finish_reason": "tool_calls",
                        "message": {
                            "content": None,
                            "tool_calls": [
                                {
                                    "type": "function",
                                    "id": "x",
                                    "function": {"name": "show_task", "arguments": "{}"},
                                }
                            ],
                        },
                    }
                ],
                "usage": {"prompt_tokens": 50, "completion_tokens": 10},
            },
        )

    provider = ChatCompletions(httpx.MockTransport(handle))
    model = Model(name="requested", endpoint="https://model.invalid/v1")
    req = compile_request(scope, model, "rules", [])
    result = await provider.complete("main", model, req)
    assert result.reported_model == "reported-version" and result.prompt == 50
    assert result.calls[0]["id"] == "x" and seen[0]["model"] == "requested"


async def test_mismatched_reported_model_never_drives_an_effect(app, provider, direct, discord):
    await app.journal.accept(direct)
    provider.answers.append(
        Reply('{"resolution":"answer","message":"test"}', reported_model="other")
    )
    assert (await app.queue.run_one()).code == "model_identity_mismatch"
    assert app.models.health["main:A"]["reported"] == "other"
    assert not discord.sent


async def test_provider_negative_paths(scope, config):
    model = Model(name="requested", endpoint="https://model.invalid/v1")
    req = compile_request(scope, model, "rules", [])
    provider = ChatCompletions(
        httpx.MockTransport(lambda req: httpx.Response(429, headers={"Retry-After": "7.5"}))
    )
    with pytest.raises(Blocked) as err:
        await provider.complete("decision", model, req)
    assert err.value.retry_after == 7.5
    with pytest.raises(Blocked, match="provider_data_denied"):
        await Models(Settings.model_validate(config), provider).infer("main", req)


async def test_shadow_inference_requires_numeric_loopback_and_approved_audience(config, scope):
    from pydantic import ValidationError

    config.update(deployment="shadow", local_shadow_inference=True)
    for model in config["models"].values():
        model.update(endpoint="https://remote.invalid/v1", data=["public"])
    with pytest.raises(ValidationError):
        Settings.model_validate(config)
    for model in config["models"].values():
        model.update(endpoint="http://127.0.0.1:1234/v1")
    cfg = Settings.model_validate(config)
    provider = ChatCompletions(
        httpx.MockTransport(
            lambda req: httpx.Response(
                200,
                json={"choices": [{"finish_reason": "stop", "message": {"content": "ok"}}]},
            )
        )
    )
    models = Models(cfg, provider)
    request = compile_request(scope, cfg.models["decision"], "fixture", [])
    assert (await models.infer("decision", request)).text == "ok"
    request = compile_request(
        scope.model_copy(update={"case": "t"}), cfg.models["main"], "fixture", []
    )
    with pytest.raises(Blocked, match="provider_data_denied"):
        await models.infer("main", request)


async def test_t10_malformed_model_json_call_still_paired(app, provider, direct):
    await app.journal.accept(direct)
    provider.answers.extend(
        [
            Reply(
                calls=(
                    {
                        "id": "x",
                        "type": "function",
                        "function": {"name": "show_task", "arguments": "{"},
                    },
                )
            ),
            {"resolution": "abstain"},
        ]
    )
    assert (await app.queue.run_one()).state == "completed"
    messages = provider.inputs[-1][1].payload()["messages"]
    assert messages[-1]["role"] == "tool" and messages[-1]["tool_call_id"] == "x"
    assert "invalid_arguments" in messages[-1]["content"]
