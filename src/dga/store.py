"""Single-writer SQLite unit of work. Callbacks run to commit/rollback off the loop."""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import sqlite3
import time
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from .domain import Blocked, Clock, Data, pack, uid

MIGRATIONS = Path(__file__).with_name("migrations")
type Args = Sequence[Any]


class InstanceLock:
    """An OS-lifetime lock on a separate empty sidecar. Never lock the data DB across I/O."""

    def __init__(self, path: str | Path):
        self.path = Path(path).resolve()
        self._lock: sqlite3.Connection | None = None

    def __enter__(self) -> InstanceLock:
        lock = self.path.with_name(self.path.name + ".owner.sqlite")
        if lock.is_symlink() or lock.is_junction():
            raise Blocked("unsafe_lock")
        conn = sqlite3.connect(lock, timeout=0, isolation_level=None)
        try:
            conn.execute("BEGIN EXCLUSIVE")
        except sqlite3.Error:
            conn.close()
            raise Blocked("another_instance") from None
        self._lock = conn
        return self

    def __exit__(self, *args: object) -> None:
        if self._lock:
            self._lock.close()
            self._lock = None


class Tx:
    """Synchronous by construction. Never hand a cursor out to an async caller."""

    def __init__(self, conn: sqlite3.Connection, now: float):
        self.conn = conn
        self.now = now

    def run(self, sql: str, args: Args = ()) -> int:
        return self.conn.execute(sql, args).rowcount

    def one(self, sql: str, args: Args = ()) -> Data | None:
        row = self.conn.execute(sql, args).fetchone()
        return None if row is None else dict(row)

    def require(self, sql: str, args: Args = ()) -> Data:
        row = self.one(sql, args)
        if row is None:
            raise Blocked("not_found")
        return row

    def all(self, sql: str, args: Args = ()) -> list[Data]:
        return [dict(row) for row in self.conn.execute(sql, args)]

    def scalar(self, sql: str, args: Args = ()) -> Any:
        row = self.conn.execute(sql, args).fetchone()
        return None if row is None else row[0]

    def audit(self, scope: str, kind: str, ref: str, code: str) -> None:
        self.run(
            "INSERT INTO audit(at,scope,kind,ref,code) VALUES(?,?,?,?,?)",
            (self.now, scope, kind, ref, code),
        )

    def link(self, task: str, refs: Sequence[str]) -> None:
        if refs:
            self.run(
                """INSERT OR IGNORE INTO dependencies(task,event)
                   SELECT ?,e.id FROM events e WHERE e.id IN (SELECT value FROM json_each(?))""",
                (task, pack(refs)),
            )

    def revoke_derivatives(self) -> None:
        # A dependency survives compaction, branching, scheduling and a restart.
        self.run(
            """UPDATE deliveries SET excerpt='',revoked=1,state='revoked' WHERE purpose='assistant'
               AND event IN (SELECT e.id FROM events e JOIN dependencies x ON e.cause=x.task
               JOIN deliveries d ON d.event=x.event WHERE d.scope=deliveries.scope AND d.revoked)"""
        )
        self.run(
            """DELETE FROM tool_outputs WHERE task IN
               (SELECT x.task FROM dependencies x JOIN deliveries d ON d.event=x.event
                JOIN tasks t ON t.id=x.task AND d.scope=t.scope WHERE d.revoked=1)"""
        )
        self.run(
            """UPDATE artifacts SET deleted=? WHERE deleted IS NULL AND creator_task IN
               (SELECT x.task FROM dependencies x JOIN deliveries d ON d.event=x.event
                JOIN tasks t ON t.id=x.task AND d.scope=t.scope WHERE d.revoked=1)""",
            (self.now,),
        )
        self.run(
            """DELETE FROM notes WHERE EXISTS (SELECT 1 FROM deliveries d JOIN json_each(notes.refs) x
               ON d.event=x.value WHERE d.scope=notes.scope AND d.revoked)"""
        )
        self.run(
            """DELETE FROM answers WHERE task IN
               (SELECT x.task FROM dependencies x JOIN deliveries d ON d.event=x.event
                JOIN tasks t ON t.id=x.task AND d.scope=t.scope WHERE d.revoked=1)"""
        )
        self.run(
            """DELETE FROM turns WHERE task IN
               (SELECT x.task FROM dependencies x JOIN deliveries d ON d.event=x.event
                JOIN tasks t ON t.id=x.task AND d.scope=t.scope WHERE d.revoked=1)"""
        )

    def step(self, run: str, phase: str, code: str, ref: str = "", **metrics: Any) -> None:
        self.run(
            "INSERT INTO steps(run,at,phase,ref,code,metrics) VALUES(?,?,?,?,?,?)",
            (run, self.now, phase, ref, code, pack(metrics)),
        )

    def controls(self, guild: str, agent: str) -> tuple[bool, tuple[int, ...]]:
        keys = ("*", guild, f"{guild}:{agent}")
        rows = {
            r["target"]: r for r in self.all("SELECT * FROM controls WHERE target IN (?,?,?)", keys)
        }
        return any(r["stopped"] for r in rows.values()), tuple(
            rows.get(k, {}).get("generation", 0) for k in keys
        )


def apply_migration(
    conn: sqlite3.Connection, version: str, script: str, *, mode: str | None = None
) -> None:
    """Execute repository-owned statements and version together, without executescript's commit."""
    checksum = hashlib.sha256(script.encode()).hexdigest()
    conn.execute("BEGIN IMMEDIATE")
    try:
        existing = conn.execute(
            "SELECT checksum FROM dga_migrations WHERE version=?", (version,)
        ).fetchone()
        if existing:
            if existing[0] != checksum:
                raise Blocked("migration_changed")
        else:
            statement = ""
            for char in script:
                statement += char
                if char == ";" and sqlite3.complete_statement(statement):
                    conn.execute(statement)
                    statement = ""
            if statement.strip():
                raise Blocked("incomplete_migration")
            if version == "001_core" and mode:
                # An interruption in a later migration must not leave the
                # database unidentified or eligible to be opened as a different mode.
                conn.execute("INSERT INTO meta VALUES('mode',?)", (mode,))
                conn.execute("INSERT INTO meta VALUES('instance',?)", (uid(),))
            conn.execute("INSERT INTO dga_migrations VALUES(?,?)", (version, checksum))
        conn.commit()
    except BaseException:
        conn.rollback()
        raise


class Store:
    def __init__(self, path: str | Path, clock: Clock = time.time):
        self.path = str(path)
        self.clock = clock
        self._pool = ThreadPoolExecutor(1, thread_name_prefix="dga-sql")
        self._db: sqlite3.Connection | None = None
        self._lock: InstanceLock | None = None

    async def open(self, *, create: bool = False, mode: str = "simulation") -> None:
        try:
            await asyncio.get_running_loop().run_in_executor(self._pool, self._open, create, mode)
        except BaseException:
            await self.close()
            raise

    def _open(self, create: bool, mode: str) -> None:
        if self._db is not None:
            raise Blocked("already_open")
        path = Path(self.path)
        memory = self.path == ":memory:"
        if not memory and (
            path.is_symlink()
            or path.is_junction()
            or path.suffix.lower() not in {".sqlite", ".sqlite3", ".db"}
        ):
            raise Blocked("invalid_database_path")
        if not memory and not path.is_file():
            if not create:
                raise Blocked("initialization_required")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch(mode=0o600, exist_ok=False)
        if not memory:
            self._lock = InstanceLock(path)
            self._lock.__enter__()
        conn = sqlite3.connect(
            ":memory:" if memory else path.resolve().as_uri() + "?mode=rw",
            uri=not memory,
            isolation_level=None,
            timeout=2,
        )
        conn.row_factory = sqlite3.Row
        try:
            tables = {
                r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
            if tables and "dga_migrations" not in tables:
                raise Blocked("not_v2_database")
            if not tables and not (create or memory):
                raise Blocked("initialization_required")
            if "meta" in tables:
                actual = conn.execute("SELECT value FROM meta WHERE key='mode'").fetchone()
                if (actual is None and not create) or (actual is not None and actual[0] != mode):
                    raise Blocked("database_mode_mismatch")
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA secure_delete=ON")
            conn.execute("PRAGMA trusted_schema=OFF")
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=FULL")
            conn.execute(
                "CREATE TABLE IF NOT EXISTS dga_migrations(version TEXT PRIMARY KEY,checksum TEXT NOT NULL)"
            )
            scripts = sorted(MIGRATIONS.glob("*.sql"))
            applied = {r[0] for r in conn.execute("SELECT version FROM dga_migrations")}
            if not scripts or applied - {s.stem for s in scripts}:
                raise Blocked("unexpected_schema")
            for script in scripts:
                apply_migration(conn, script.stem, script.read_text(encoding="utf-8"), mode=mode)
            conn.execute("INSERT OR IGNORE INTO meta VALUES('mode',?)", (mode,))
            conn.execute("INSERT OR IGNORE INTO meta VALUES('instance',?)", (uid(),))
            self._db = conn
        except BaseException:
            conn.close()
            raise

    def _call[T](self, fn: Callable[[Tx], T], write: bool) -> T:
        conn = self._db
        if conn is None:
            raise Blocked("store_closed")
        if not write:
            conn.execute("PRAGMA query_only=ON")
        try:
            conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            result = fn(Tx(conn, self.clock()))
            if inspect.isawaitable(result):
                raise TypeError("async callback inside database transaction")
            conn.commit()
            return result
        except BaseException:
            conn.rollback()
            raise
        finally:
            if not write:
                conn.execute("PRAGMA query_only=OFF")

    async def write[T](self, fn: Callable[[Tx], T]) -> T:
        return await asyncio.get_running_loop().run_in_executor(self._pool, self._call, fn, True)

    async def read[T](self, fn: Callable[[Tx], T]) -> T:
        return await asyncio.get_running_loop().run_in_executor(self._pool, self._call, fn, False)

    async def rows(self, sql: str, args: Args = ()) -> list[Data]:
        return await self.read(lambda t: t.all(sql, args))

    def _close(self) -> None:
        if self._db is not None:
            self._db.close()
            self._db = None
        if self._lock:
            self._lock.__exit__()
            self._lock = None

    async def close(self) -> None:
        if self._db or self._lock:
            await asyncio.get_running_loop().run_in_executor(self._pool, self._close)
        self._pool.shutdown()
