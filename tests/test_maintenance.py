import asyncio
import sqlite3
from pathlib import Path

import pytest
import yaml

from src.dga.__main__ import dispatch, parser
from src.dga.app import App
from src.dga.config import Settings, load
from src.dga.domain import Blocked, Outcome, pack
from src.dga.maintenance import (
    backup,
    emergency_stop,
    hold,
    inventory,
    release_restored,
    restore,
    retention,
)
from src.dga.queue import enqueue
from src.dga.service import mirror, preflight, workers
from src.dga.store import Store


def test_example_is_unarmed():
    cfg = load(Path("config.v2.example.yaml"))
    assert cfg.deployment == "simulation" and not cfg.armed_guilds
    with pytest.raises(Blocked, match="explicit_cutover_required"):
        preflight(cfg, ["1001"], False)


async def test_cli_only_explicit_config(config, tmp_path):
    file = tmp_path / "example.yaml"
    file.write_text(yaml.safe_dump(config), encoding="utf8")
    cli = parser()
    assert (await dispatch(cli.parse_args(["check", "--config", str(file)])))[
        "live_connection"
    ] is False
    assert not Path(config["database"]).exists()
    assert (await dispatch(cli.parse_args(["init", "--config", str(file)])))["migrations"] >= 9
    with pytest.raises(Blocked, match="new_database_required"):
        await dispatch(cli.parse_args(["init", "--config", str(file)]))
    assert (await dispatch(cli.parse_args(["migrate", "--config", str(file)])))[
        "database"
    ] == "ready"
    file.write_text("deployment: bad\ninvalid: MUST_NOT_APPEAR\n", encoding="utf8")
    with pytest.raises(Blocked) as failure:
        load(file)
    assert "MUST_NOT_APPEAR" not in str(failure.value)


async def test_concurrent_writer_rejected_local_stop_independent(app, scope, direct):
    second = Store(app.settings.database)
    with pytest.raises(Blocked, match="another_instance"):
        await second.open()
    await app.journal.accept(direct)
    assert emergency_stop(app.settings)["admission"] == "stopped"
    assert not await app.queue.run_one()
    await app.queue.control("*", False)
    assert await app.store.write(app.queue.claim)


async def test_t42_backup_restore_includes_all_versions_stops_replay(
    config, build, scope, tmp_path, provider, discord, clock
):
    config["files"] = {"root": str(tmp_path / "blob-store"), "enabled": True}
    first = await build()
    await first.store.write(lambda t: enqueue(t, scope, "scheduled", "x", "restore test"))
    w = await first.store.write(first.queue.claim)
    a = await first.artifacts.save(w, "one", "session", "draft.md", "md", b"v1")
    b = await first.artifacts.save(
        w, "two", "session", "draft.md", "md", b"v2", edit=a.data["id"], expected=1
    )
    await first.artifacts.export(w, b.data, "export")
    folder = tmp_path / "backup"
    with pytest.raises(Blocked, match="another_instance"):
        backup(first.settings, folder)
    await first.close()
    assert backup(first.settings, folder)["versions"] == 2
    with pytest.raises(Blocked, match="new_restore_target_required"):
        restore(first.settings, folder)
    config["database"] = str(tmp_path / "restored.db")
    config["files"]["root"] = str(tmp_path / "restored-blobs")
    cfg = Settings.model_validate(config)
    assert restore(cfg, folder)["reconciliation_required"]
    restored = App(cfg, discord, provider, clock)
    await restored.open()
    try:
        assert await restored.store.read(hold)
        with pytest.raises(Blocked, match="restore_review_required"):
            await restored.queue.control("*", False)
        assert not await restored.store.rows("SELECT id FROM exports")
        await restored.store.write(release_restored)
        assert not await restored.store.read(hold)
        assert await restored.store.rows("SELECT state,held FROM tasks") == [
            {"state": "blocked", "held": 1}
        ]
        assert not await restored.queue.run_one()
        rows = await restored.store.rows(
            "SELECT blob,digest FROM artifact_versions ORDER BY version"
        )
        assert [await restored.artifacts.content(r) for r in rows] == [b"v1", b"v2"]
    finally:
        await restored.close()


async def test_never_install_over_v1(tmp_path):
    path = tmp_path / "old.db"
    db = sqlite3.connect(path)
    try:
        db.executescript(Path("migrations/001_initial.sql").read_text("utf8"))
        db.execute(
            "INSERT INTO tasks(guild_id,agent_name,task_type,payload) VALUES('1','A','mention','untrusted')"
        )
        db.commit()
    finally:
        db.close()
    assert inventory(path)["quarantined_pending"] == 1
    assert "untrusted" not in str(inventory(path))
    with pytest.raises(Blocked, match="not_v2_database"):
        await Store(path).open(create=True)


async def test_t42_partial_first_install_retains_its_identity(tmp_path, monkeypatch):
    from src.dga import store

    db = tmp_path / "interruption.db"
    original = store.apply_migration

    def interrupt(conn, version, script, **kw):
        if version == "002_attention":
            raise RuntimeError("synthetic interruption")
        return original(conn, version, script, **kw)

    monkeypatch.setattr(store, "apply_migration", interrupt)
    with pytest.raises(RuntimeError):
        await Store(db).open(create=True, mode="shadow")
    monkeypatch.setattr(store, "apply_migration", original)
    with pytest.raises(Blocked, match="database_mode_mismatch"):
        await Store(db).open(mode="live")
    fresh = Store(db)
    await fresh.open(mode="shadow")
    try:
        assert await fresh.read(lambda t: t.scalar("SELECT count(*) FROM dga_migrations")) == len(
            list(store.MIGRATIONS.glob("*.sql"))
        )
    finally:
        await fresh.close()


async def test_retention_minimizes_evidence(app, direct, provider, clock):
    await app.journal.accept(direct)
    provider.answers.append({"resolution": "abstain"})
    await app.queue.run_one()
    clock.advance(32 * 86400)
    await app.store.write(lambda t: retention(t, 30))
    assert await app.store.rows("SELECT excerpt,revoked FROM deliveries") == [
        {"excerpt": "", "revoked": 1}
    ]
    assert not await app.store.rows("SELECT * FROM turns")
    assert await app.store.rows("SELECT state FROM tasks") == [{"state": "completed"}]


async def test_shadow_mirror_has_no_live_output(config, build, direct, provider, tmp_path, discord):
    config["deployment"] = "shadow"
    app = await build()
    file = tmp_path / "mirror.jsonl"
    file.write_text(pack(direct.model_dump()) + "\n", encoding="utf8")
    assert await mirror(app, file) == 1
    provider.answers.append({"resolution": "answer", "message": "simulated"})
    assert await app.queue.run_one() == Outcome("blocked", "read_only")
    assert not discord.sent


async def test_real_worker_pools_do_not_wait_for_attention(app, direct, provider):
    await app.journal.accept(direct)
    provider.answers.append({"resolution": "answer", "message": "test"})
    stop = asyncio.Event()
    pool = asyncio.create_task(workers(app, stop))
    try:
        await asyncio.wait_for(provider.started.wait(), 3)
    finally:
        stop.set()
        await asyncio.wait_for(pool, 4)
    assert await app.store.rows("SELECT state FROM tasks") == [{"state": "completed"}]
