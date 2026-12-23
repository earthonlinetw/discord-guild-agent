"""Explicit entrypoint: importing src.dga performs no I/O."""

import argparse
import asyncio
import json
import sys
from pathlib import Path

from .app import App
from .config import load
from .demo import demo
from .domain import Blocked, Data
from .maintenance import backup, emergency_stop, inventory, release_restored, restore, retention
from .replay import replay
from .service import Unconfigured, mirror, serve
from .simulation import SimDiscord


async def dispatch(args: argparse.Namespace) -> Data:
    command = args.command
    if command == "demo":
        return await demo()
    if command == "replay":
        return await replay(args.slots, merge=not args.independent)
    if command == "legacy-inventory":
        return inventory(args.source)
    cfg = load(args.config)
    if command == "check":
        # Build the same registry and validate tool allowlists, without opening a store.
        probe = App(cfg, SimDiscord(), Unconfigured())
        await probe.close()
        return {
            "schema": "valid",
            "deployment": cfg.deployment,
            "guild_count": len(cfg.guilds),
            "personas": len(cfg.agents),
            "credentials": "not checked",
            "live_connection": False,
        }
    if command == "backup":
        return backup(cfg, args.destination)
    if command == "restore":
        return restore(cfg, args.source)
    if command == "stop":
        return emergency_stop(cfg)
    if command == "serve":
        await serve(cfg, args.arm_guild, args.sync_commands)
        return {"service": "stopped"}
    if command == "init" and (Path(cfg.database).exists() or cfg.database == ":memory:"):
        raise Blocked("new_database_required")
    app = App(cfg, SimDiscord(), Unconfigured())
    await app.open(create=command == "init")
    try:
        if command == "review-restore":
            if not args.reconciled:
                raise Blocked("restore_review_required")
            await app.store.write(lambda t: retention(t, cfg.limits.retention_days))
            await app.store.write(release_restored)
            return {"review": "recorded", "admission": "stopped", "old_tasks": "held"}
        if command == "resume-offline":
            if not args.reviewed:
                raise Blocked("review_required")
            await app.queue.control("*", False)
            return {"global_admission": "resumed", "cancelled_tasks": "unchanged"}
        if command == "mirror":
            return {"admitted": await mirror(app, args.source), "live": False}
        if command == "cleanup":
            await app.store.write(lambda t: retention(t, cfg.limits.retention_days))
            return {"orphan_blobs_removed": await app.artifacts.cleanup()}
        return {
            "database": "ready",
            "migrations": len(await app.store.rows("SELECT version FROM dga_migrations")),
        }
    finally:
        await app.close()


def parser() -> argparse.ArgumentParser:
    cli = argparse.ArgumentParser(prog="dga", description="DGA v2 · isolated guild governance")
    sub = cli.add_subparsers(dest="command", required=True)
    sub.add_parser("demo", help="Run an isolated trial, crash and review with fakes")
    experiment = sub.add_parser("replay", help="Run a synthetic 360-event scheduling comparison")
    experiment.add_argument("--slots", type=int, default=4)
    experiment.add_argument("--independent", action="store_true")
    legacy = sub.add_parser("legacy-inventory", help="Count rows in an explicit offline v1 copy")
    legacy.add_argument("--source", type=Path, required=True)
    for name in (
        "check",
        "init",
        "migrate",
        "backup",
        "restore",
        "review-restore",
        "resume-offline",
        "mirror",
        "stop",
        "cleanup",
        "serve",
    ):
        p = sub.add_parser(name)
        p.add_argument(
            "--config",
            required=True,
            type=Path,
            help="Operator-selected v2 YAML, never v1 settings",
        )
        if name == "serve":
            p.add_argument(
                "--arm-guild",
                action="append",
                default=[],
                help="Repeat for every explicitly authorized live guild",
            )
            p.add_argument(
                "--sync-commands",
                action="store_true",
                help="Explicitly register guild commands in live mode",
            )
        if name == "backup":
            p.add_argument("--destination", type=Path, required=True)
        if name in {"restore", "mirror"}:
            p.add_argument("--source", type=Path, required=True)
        if name == "review-restore":
            p.add_argument(
                "--reconciled",
                action="store_true",
                help="Confirm manual review of effects and erasure records",
            )
        if name == "resume-offline":
            p.add_argument(
                "--reviewed",
                action="store_true",
                help="Confirm review of pending work before lifting global stop",
            )
    return cli


def main() -> None:
    args = parser().parse_args()
    try:
        result = asyncio.run(dispatch(args))
    except KeyboardInterrupt:
        return
    except Exception as exc:
        # Even parser errors can include sensitive values. Print only fixed error codes.
        print("DGA:", exc.code if isinstance(exc, Blocked) else "operation_failed", file=sys.stderr)
        raise SystemExit(1) from None
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
