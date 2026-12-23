"""Offline rehearsal, narrow legacy inventory and versioned blob-aware snapshots."""

from __future__ import annotations

import hashlib
import sqlite3
from contextlib import closing
from pathlib import Path

from .artifacts import Blobs
from .config import Settings
from .domain import Blocked, Data, pack, unpack
from .store import InstanceLock, Tx


def read_only(file: Path) -> sqlite3.Connection:
    if (
        file.suffix.lower() not in {".db", ".sqlite", ".sqlite3"}
        or file.is_symlink()
        or file.is_junction()
        or not file.is_file()
    ):
        raise Blocked("invalid_source")
    db = sqlite3.connect(file.resolve().as_uri() + "?mode=ro", uri=True)
    db.execute("PRAGMA query_only=ON")
    db.execute("PRAGMA trusted_schema=OFF")
    return db


def inventory(file: Path) -> Data:
    """A v1 *copy* only. Never copy or print old text, parameters or member data."""
    with closing(read_only(file)) as db:
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {"messages", "memory", "tasks", "migrations", "agents", "summaries"} <= tables:
            raise Blocked("not_legacy")
        counts = {
            name: db.execute(f"SELECT count(*) FROM {name}").fetchone()[0]
            for name in ("agents", "messages", "memory", "summaries", "tasks", "migrations")
        }
        pending = db.execute(
            """SELECT count(*) FROM tasks WHERE lower(status) IN ('queued','processing','retry')"""
        ).fetchone()[0]
        return {"tables": counts, "quarantined_pending": pending, "automatically_replayed": 0}


def verify(db: sqlite3.Connection, cfg: Settings) -> tuple[str, list[tuple[str, str]]]:
    if (
        db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]
        or db.execute("PRAGMA foreign_key_check").fetchall()
    ):
        raise Blocked("integrity_failure")
    mode = db.execute("SELECT value FROM meta WHERE key='mode'").fetchone()
    if not mode or mode[0] != cfg.deployment:
        raise Blocked("database_mode_mismatch")
    instance = db.execute("SELECT value FROM meta WHERE key='instance'").fetchone()[0]
    rows = db.execute("SELECT blob,digest FROM artifact_versions").fetchall()
    if rows and not cfg.files.enabled:
        raise Blocked("artifacts_required")
    return instance, rows


def checksum(path: Path) -> str:
    with path.open("rb") as fp:
        return hashlib.file_digest(fp, "sha256").hexdigest()


def copy_store(src: sqlite3.Connection, target: Path) -> None:
    target.touch(mode=0o600, exist_ok=False)
    with closing(sqlite3.connect(target)) as dst:
        src.backup(dst)
        dst.execute("PRAGMA journal_mode=DELETE")


def backup(cfg: Settings, destination: Path) -> Data:
    path = Path(cfg.database)
    if (
        not path.is_file()
        or destination.exists()
        or Path(cfg.files.root).resolve() in destination.resolve().parents
    ):
        raise Blocked("dedicated_backup_required")
    with InstanceLock(path), closing(read_only(path)) as db:
        instance, blobs = verify(db, cfg)
        destination.mkdir(mode=0o700, parents=True, exist_ok=False)
        target = destination / "state.db"
        copy_store(db, target)
        if cfg.files.enabled:
            source = Blobs(cfg.files.root, cfg.files.max_bytes)
            copy = Blobs(str(destination / "artifacts"), cfg.files.max_bytes)
            source.initialize(instance, False)
            copy.initialize(instance, True)
            for key, digest in blobs:
                copy.stage(key, source.read(key, digest))
        manifest = {"format": 1, "database": checksum(target), "blobs": len(blobs)}
        (destination / "manifest.json").write_text(pack(manifest), encoding="utf8")
        return {"snapshot": "verified", "versions": len(blobs)}


def restore(cfg: Settings, source: Path) -> Data:
    """Never overwrite a file, reuse an old workspace, re-arm, or drain restored work."""
    target = Path(cfg.database)
    if (
        target.suffix.lower() not in {".db", ".sqlite", ".sqlite3"}
        or target.exists()
        or (cfg.files.enabled and Path(cfg.files.root).exists())
    ):
        raise Blocked("new_restore_target_required")
    manifest_file = source / "manifest.json"
    path = source / "state.db"
    if (
        source.is_symlink()
        or source.is_junction()
        or manifest_file.is_symlink()
        or path.is_symlink()
        or manifest_file.stat().st_size > 1024
    ):
        raise Blocked("invalid_snapshot")
    manifest = unpack(manifest_file.read_text(encoding="utf8"))
    if manifest.get("format") != 1 or manifest.get("database") != checksum(path):
        raise Blocked("snapshot_checksum")
    target.parent.mkdir(parents=True, exist_ok=True)
    with InstanceLock(target), closing(read_only(path)) as db:
        instance, blobs = verify(db, cfg)
        if len(blobs) != manifest["blobs"]:
            raise Blocked("snapshot_mismatch")
        if cfg.files.enabled:
            src = Blobs(str(source / "artifacts"), cfg.files.max_bytes)
            src.initialize(instance, False)
            dst = Blobs(cfg.files.root, cfg.files.max_bytes)
            dst.initialize(instance, True)
            for key, digest in blobs:
                dst.stage(key, src.read(key, digest))
        # Create a stopped staging DB, not a potentially armed target between transactions.
        part = target.with_name(target.name + ".restoring")
        copy_store(db, part)
        with closing(sqlite3.connect(part)) as new:
            new.execute("INSERT OR REPLACE INTO meta VALUES('restore_hold','1')")
            new.execute(
                """INSERT INTO controls(target,stopped,generation,changed) VALUES('*',1,1,strftime('%s','now'))
                   ON CONFLICT(target) DO UPDATE SET stopped=1,generation=generation+1"""
            )
            new.execute("DELETE FROM exports")
            new.execute("UPDATE world SET stale=1")
            new.commit()
            verify(new, cfg)
        if target.exists():
            raise Blocked("new_restore_target_required")
        part.rename(target)
    return {"restored": "stopped", "versions": len(blobs), "reconciliation_required": True}


def hold(tx: Tx) -> bool:
    return bool(tx.scalar("SELECT value FROM meta WHERE key='restore_hold'") == "1")


def emergency_stop(cfg: Settings) -> Data:
    """Local OS operator path, independent of Discord, dashboard and model health."""
    db = Path(cfg.database)
    if not db.is_file() or db.is_symlink() or db.suffix not in {".db", ".sqlite", ".sqlite3"}:
        raise Blocked("invalid_database_path")
    with closing(sqlite3.connect(db.resolve().as_uri() + "?mode=rw", uri=True, timeout=3)) as conn:
        conn.execute("PRAGMA trusted_schema=OFF")
        conn.execute("BEGIN IMMEDIATE")
        if conn.execute("SELECT value FROM meta WHERE key='mode'").fetchone() != (cfg.deployment,):
            raise Blocked("database_mode_mismatch")
        conn.execute(
            """INSERT INTO controls(target,stopped,generation,changed) VALUES('*',1,1,strftime('%s','now'))
               ON CONFLICT(target) DO UPDATE SET stopped=1,generation=generation+1,
               changed=excluded.changed"""
        )
        conn.execute(
            "INSERT INTO audit(at,scope,kind,ref,code) VALUES(strftime('%s','now'),'*','control','*','local_stop')"
        )
        conn.commit()
    return {"admission": "stopped", "in_flight": "reconcile"}


def release_restored(tx: Tx) -> None:
    if not hold(tx):
        raise Blocked("not_restored")
    # Restored tasks were observed in the past. Quarantine them, including
    # operator-initiated sync and old delivery claims. No automatic replay.
    tx.run(
        "UPDATE tasks SET state='blocked',held=1,code='restored' WHERE state NOT IN ('completed','failed','cancelled')"
    )
    tx.run(
        "UPDATE runs SET state='interrupted',code='restored',ended=? WHERE state='running'",
        (tx.now,),
    )
    tx.run(
        "UPDATE effects SET state='unknown',code='restored' WHERE state IN ('dispatching','prepared')"
    )
    tx.run("UPDATE deliveries SET state='blocked' WHERE state IN ('pending','claimed')")
    tx.run("UPDATE wakeups SET state='blocked' WHERE state='scheduled'")
    # Reviews must survive restore. Re-open only a read-first review schedule,
    # without authorizing automatic revocation of a historical grant.
    tx.run(
        "UPDATE cases SET attribution='unattributed' WHERE phase IN ('trial','retained','review_due')"
    )
    tx.run("UPDATE wakeups SET state='scheduled' WHERE state='blocked' AND kind='case_review'")
    tx.run("UPDATE watches SET cancelled=1,generation=generation+1 WHERE NOT cancelled")
    tx.run("UPDATE meta SET value='0' WHERE key='restore_hold'")
    tx.audit("*", "restore", "", "reviewed_still_stopped")


def retention(t: Tx, days: int) -> None:
    """Minimize content, retaining IDs and non-content audit evidence for recovery."""
    cutoff = t.now - days * 86400
    t.run("DELETE FROM sources WHERE expires<=?", (t.now,))
    t.run("DELETE FROM tool_outputs WHERE expires<=?", (t.now,))
    t.run(
        "DELETE FROM notes WHERE expires<=? OR EXISTS (SELECT 1 FROM deliveries d JOIN json_each(notes.refs) x ON d.event=x.value WHERE d.scope=notes.scope AND d.revoked)",
        (t.now,),
    )
    t.run("DELETE FROM answers WHERE created<?", (cutoff,))
    t.run("UPDATE decisions SET reason='' WHERE created<? AND reason!=''", (cutoff,))
    t.run("UPDATE attention SET topic='' WHERE last_at<? AND topic!=''", (cutoff,))
    t.run("UPDATE votes SET reason='' WHERE created<? AND reason!=''", (cutoff,))
    t.run("UPDATE proposals SET purpose='',amendment=NULL WHERE closed<?", (cutoff,))
    t.run(
        "UPDATE cases SET question='' WHERE updated<? AND phase IN ('closed','withdrawn','denied','removed','revoked')",
        (cutoff,),
    )
    t.run(
        "UPDATE case_events SET reason='' WHERE created<? AND case_id IN (SELECT id FROM cases WHERE phase IN ('closed','withdrawn','denied','removed','revoked'))",
        (cutoff,),
    )
    t.run(
        """UPDATE deliveries SET excerpt='',attachments='[]',revoked=1 WHERE event IN
           (SELECT id FROM events WHERE received<?) AND NOT revoked AND NOT EXISTS(
               SELECT 1 FROM cases c WHERE c.scope=deliveries.scope AND
               c.phase NOT IN ('closed','withdrawn','denied','removed','revoked')
           )""",
        (cutoff,),
    )
    t.revoke_derivatives()
    t.run(
        """DELETE FROM turns WHERE task IN
           (SELECT id FROM tasks WHERE updated<? AND state IN ('completed','failed','cancelled'))""",
        (cutoff,),
    )
    t.run(
        "UPDATE tasks SET goal='',checkpoint='{}',owner='' WHERE updated<? AND state IN ('completed','cancelled','failed')",
        (cutoff,),
    )
    t.run(
        "UPDATE events SET actor=NULL WHERE received<? AND NOT EXISTS(SELECT 1 FROM deliveries d WHERE d.event=events.id AND NOT revoked)",
        (cutoff,),
    )
    t.run(
        "UPDATE wakeups SET purpose='' WHERE state IN ('cancelled','fired') AND created<?",
        (cutoff,),
    )
    t.run("UPDATE watches SET purpose='' WHERE expires<? OR cancelled=1", (cutoff,))
    t.run(
        "UPDATE layout_runs SET before_json='[]',plan_json='[]' WHERE created<? AND task IN (SELECT id FROM tasks WHERE state IN ('completed','failed','cancelled'))",
        (cutoff,),
    )
