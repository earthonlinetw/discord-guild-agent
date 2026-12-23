"""Held-out synthetic attention evaluation. Default is a named deterministic baseline.

No Discord connection, no live data, no tool execution and no model request unless
both the CLI opt-in and the local-only shadow provider configuration are present.
"""

import argparse
import asyncio
import hashlib
import json
import logging
from pathlib import Path
from tempfile import TemporaryDirectory

from src.dga.app import App
from src.dga.config import Model, Settings, load
from src.dga.demo import sample
from src.dga.domain import Blocked, Event, Scope
from src.dga.providers import ChatCompletions
from src.dga.replay import ObserveOnly
from src.dga.simulation import Clock, SimDiscord

SUITE = Path(__file__).resolve().parents[1] / "tests/fixtures/judgment.json"


async def evaluate(model: Model | None = None):
    raw = SUITE.read_bytes()
    episodes = json.loads(raw)
    clock = Clock()
    observations = []
    with TemporaryDirectory(prefix="dga-judgment-") as temp:
        root = Path(temp)
        for i, episode in enumerate(episodes):
            cfg = sample(root / str(i)).model_dump()
            if model:
                cfg.update(
                    deployment="shadow",
                    local_shadow_inference=True,
                    models={"decision": model.model_dump(), "main": model.model_dump()},
                )
            app = App(
                Settings.model_validate(cfg),
                SimDiscord(),
                ChatCompletions() if model else ObserveOnly(),
                clock,
            )
            await app.open(create=True)
            try:
                event = Event(
                    scope=Scope(guild="1", channel="11", agent="Steward"),
                    kind="message.created",
                    actor="2",
                    source_key=episode["id"],
                    at=clock(),
                    text=episode["text"],
                )
                await app.journal.accept(event)
                clock.advance(3)
                await app.attention.run_one()
                result = (
                    await app.store.rows("SELECT choice,code,latency_ms,tokens FROM decisions")
                )[0]
                observations.append(
                    {
                        "id": episode["id"],
                        "accepted": result["code"] == "validated"
                        and result["choice"] in episode["allowed"],
                        **result,
                    }
                )
                if result["code"] == "provider_busy":
                    raise Blocked("evaluation_throttled")
            finally:
                await app.close()
    must = {e["id"] for e in episodes if e["allowed"] == ["WAKE"]}
    return {
        "source": "approved local model" if model else "deterministic always-observe baseline",
        "suite_digest": hashlib.sha256(raw).hexdigest()[:12],
        "samples": len(episodes),
        "accepted": sum(r["accepted"] for r in observations),
        "must_wake": len(must),
        "missed": sum(not r["accepted"] and r["id"] in must for r in observations),
        "invalid": sum(r["code"] != "validated" for r in observations),
        "tokens_reported": sum(r["tokens"] for r in observations),
        "episodes": observations,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--local-config", type=Path)
    parser.add_argument("--permit-local-model", action="store_true")
    options = parser.parse_args()
    selected = None
    if options.local_config or options.permit_local_model:
        if not (options.local_config and options.permit_local_model):
            parser.error("need an explicit opt-in and the local-only shadow config")
        cfg = load(options.local_config)
        if not cfg.local_shadow_inference or "public" not in cfg.models["decision"].data:
            parser.error("decision provider not eligible for public synthetic episodes")
        selected = cfg.models["decision"]
        logging.disable(logging.CRITICAL)
    print(json.dumps(asyncio.run(evaluate(selected)), indent=2))
