"""Lifecycle for the local operator server and the explicitly armed Discord process."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from contextlib import ExitStack, suppress
from pathlib import Path

from .adapters.discord import DiscordTransport
from .adapters.gateway import AgentClient, Clients
from .adapters.rest import DiscordHTTP
from .app import App
from .config import Model, Settings, credential
from .context import Request
from .domain import Blocked, Event, Role, unpack
from .maintenance import hold, retention
from .providers import ChatCompletions, Reply
from .simulation import SimDiscord
from .store import InstanceLock


class Unconfigured:
    """Offline inspection is explicitly unavailable for inference, not a fake answer."""

    external = False

    async def complete(self, role: Role, model: Model, request: Request) -> Reply:
        raise Blocked("offline_no_provider")


def preflight(cfg: Settings, armed: list[str], sync: bool) -> None:
    if set(armed) != set(cfg.armed_guilds) or (sync and cfg.deployment != "live"):
        raise Blocked("explicit_cutover_required")
    if cfg.deployment == "live":
        for gid in cfg.armed_guilds:
            g = cfg.guilds[gid]
            for name in g.agents:
                agent = cfg.agents[name]
                if agent.bot_token_env:
                    credential(agent.bot_token_env)
            if g.roles and "case" not in cfg.model("main", g.primary).data:
                raise Blocked("case_model_not_approved")
    if cfg.deployment == "live" or cfg.local_shadow_inference:
        for m in [
            *cfg.models.values(),
            *(m for a in cfg.agents.values() for m in (a.main, a.council) if m),
        ]:
            if m.api_key_env:
                credential(m.api_key_env)
    if cfg.dashboard.enabled:
        if len(credential(cfg.dashboard.token_env)) < 32:
            raise Blocked("dashboard_credential_required")
    elif cfg.deployment != "live":
        raise Blocked("offline_dashboard_disabled")


async def workers(app: App, stop: asyncio.Event) -> None:
    """Separate attention and main pools so triage latency never consumes guaranteed slots."""

    async def loop(fn: Callable[[], Awaitable[object]], delay: float) -> None:
        while not stop.is_set():
            result = await fn()
            if result and delay < 1:
                await asyncio.sleep(0)
                continue
            with suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), delay)

    async def maintain() -> None:
        await app.store.write(lambda t: retention(t, app.settings.limits.retention_days))
        await app.artifacts.cleanup()

    async with asyncio.TaskGroup() as group:
        group.create_task(loop(maintain, 3600))
        group.create_task(loop(app.scheduler.tick, 0.75))
        for _ in range(app.settings.limits.workers):
            group.create_task(loop(app.queue.run_one, 0.25))
        for _ in range(app.settings.models["decision"].concurrency):
            group.create_task(loop(app.attention.run_one, 0.4))


async def mirror(app: App, source: Path) -> int:
    """Ingest a deliberately supplied redacted offline mirror, never a Gateway subscription."""
    if (
        app.settings.deployment != "shadow"
        or source.suffix != ".jsonl"
        or source.stat().st_size > 10_000_000
    ):
        raise Blocked("invalid_mirror")
    count = 0
    with source.open(encoding="utf-8-sig") as fp:
        for line in fp:
            if not line.strip():
                continue
            event = Event.model_validate(unpack(line))
            if await app.journal.accept(event):
                count += 1
    return count


async def serve(cfg: Settings, armed: list[str], sync: bool = False) -> None:
    preflight(cfg, armed, sync)
    # Libraries can log URLs including signed query strings or raw exception bodies.
    for name in ("httpx", "httpcore", "discord", "aiohttp", "uvicorn.access"):
        log = logging.getLogger(name)
        log.handlers = [logging.NullHandler()]
        log.propagate = False
    clients = Clients()
    live = cfg.deployment == "live"
    api = DiscordHTTP(cfg) if live else None
    app = App(
        cfg,
        DiscordTransport(cfg, api, clients.ready, clients.voice) if api else SimDiscord(),
        ChatCompletions() if live or cfg.local_shadow_inference else Unconfigured(),
    )
    stop = asyncio.Event()
    dashboard = None
    if cfg.dashboard.enabled:
        import uvicorn

        from .dashboard import create_dashboard

        dashboard = uvicorn.Server(
            uvicorn.Config(
                create_dashboard(app),
                host="127.0.0.1",
                port=cfg.dashboard.port,
                access_log=False,
                proxy_headers=False,
                log_level="critical",
                server_header=False,
            )
        )

    async def ui() -> None:
        if dashboard:
            try:
                await dashboard.serve()
            finally:
                stop.set()

    async def connect(client: AgentClient) -> None:
        try:
            await client.connect_bot()
        finally:
            stop.set()

    async def start_workers() -> None:
        if live:
            async with asyncio.timeout(90):
                while not all(b.bound and b.is_ready() for b in clients.bots.values()):
                    if stop.is_set():
                        return
                    await asyncio.sleep(0.2)
            if sync:
                await clients.request_sync(app)
        await workers(app, stop)

    with ExitStack() as locks:
        try:
            if live:
                directory = Path.home() / ".dga" / "writers"
                directory.mkdir(mode=0o700, parents=True, exist_ok=True)
                for gid in sorted(armed):
                    locks.enter_context(InstanceLock(directory / gid))
            await app.open()
            if await app.store.read(hold):
                raise Blocked("restore_review_required")
            if live:
                app.effects.authorized.update(armed)
                for gid in armed:
                    for name in cfg.guilds[gid].agents:
                        if cfg.agents[name].bot_id and name not in clients.bots:
                            clients.bots[name] = AgentClient(app, name)
            async with asyncio.TaskGroup() as group:
                if dashboard:
                    group.create_task(ui())
                for client in clients.bots.values():
                    group.create_task(connect(client))
                worker = group.create_task(start_workers())
                try:
                    await stop.wait()
                finally:
                    stop.set()
                    app.effects.authorized.clear()
                    if dashboard:
                        dashboard.should_exit = True
                    try:
                        await asyncio.wait_for(asyncio.shield(worker), timeout=10)
                    except TimeoutError:
                        worker.cancel()
                    await asyncio.gather(
                        *(b.close() for b in clients.bots.values()), return_exceptions=True
                    )
        finally:
            if api:
                await api.close()
            await app.close()
