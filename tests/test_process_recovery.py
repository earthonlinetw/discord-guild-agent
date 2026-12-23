import json
import subprocess
import sys
from pathlib import Path

from src.dga.app import App
from src.dga.demo import sample
from src.dga.replay import replay
from src.dga.simulation import Clock, Scripted, SimDiscord


async def test_t05_t37_real_process_death_at_remote_boundary(tmp_path):
    root = Path(__file__).resolve().parents[1]
    script = root / "tests/fixtures/crash_after_grant.py"
    result = subprocess.run(
        [
            sys.executable,
            "-B",
            "-c",
            "import runpy,sys; runpy.run_path(sys.argv.pop(1),run_name='__main__')",
            str(script),
            str(tmp_path),
        ],
        cwd=root,
        capture_output=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 93
    remote = SimDiscord()
    for g, user, role, op in json.loads((tmp_path / "fake-remote.json").read_text("utf8")):
        remote.memberships[g, user, role] = op
    assert len(remote.memberships) == 1
    clock = Clock()
    clock.advance(241)
    provider = Scripted()
    app = App(sample(tmp_path), remote, provider, clock)
    await app.open()
    try:
        assert await app.store.rows("SELECT state FROM effects") == [{"state": "dispatching"}]
        assert (await app.queue.run_one()).code == "trial"
        assert not remote.sent and not provider.inputs
        assert await app.store.rows("SELECT state FROM effects") == [{"state": "verified"}]
        assert await app.store.rows("SELECT state FROM wakeups") == [{"state": "scheduled"}]
        ref = await app.store.read(
            lambda t: t.scalar("SELECT ref FROM case_events WHERE ref IS NOT NULL")
        )
        provider.answers.append(
            {"decision": "retain", "evidence_refs": [ref], "reason": "reviewed"}
        )
        clock.advance(604800)
        await app.tick()
        assert await app.store.rows("SELECT phase FROM cases") == [{"phase": "retained"}]
        assert not remote.sent and len(provider.inputs) == 1
    finally:
        await app.close()


async def test_t03_t40_real_delivery_queue_replay():
    result = await replay()
    assert result["events"] == 360
    assert result["calls"] == 244 and result["pending_60s"] == 4
    assert result["p95_wait_seconds"] == 2 and result["drain_second"] == 61
