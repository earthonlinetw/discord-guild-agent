"""Composition root used by replay, the daemon and integration tests alike."""

from __future__ import annotations

import asyncio
import time

from .artifacts import Artifacts
from .attention import Attention
from .config import Settings
from .council import Council
from .domain import Blocked, Clock
from .effects import Effects, Transport
from .governance import Governance
from .interactions import Interactions
from .journal import Journal
from .memory import Memory
from .objectives import Objectives
from .providers import Models, Provider
from .queue import Queue
from .runtime import Runtime
from .scheduler import Scheduler
from .store import Store
from .tools import attention as attention_tools
from .tools import skills
from .tools.catalog import Catalog
from .tools.discord import DiscordTools
from .tools.media import Media
from .tools.notices import Notices
from .web import Research


class App:
    def __init__(
        self, settings: Settings, transport: Transport, provider: Provider, clock: Clock = time.time
    ):
        self.settings = settings
        self.store = Store(settings.database, clock)
        self.queue = Queue(self.store, settings)
        self.effects = Effects(self.queue, transport)
        self.journal = Journal(self.store, settings)
        self.scheduler = Scheduler(self.store, settings)
        self.models = Models(settings, provider, clock)
        self.catalog = Catalog(self.effects)
        self.runtime = Runtime(self.effects, self.models, self.catalog)
        self.interactions = Interactions(self.queue)
        self.attention = Attention(self.effects, self.models, self.journal, self.scheduler)
        attention_tools.register(self.catalog, self.scheduler)
        self.memory = Memory(self.runtime)
        self.council = Council(self.runtime, self.scheduler)
        self.cases = Governance(self.runtime, self.scheduler, self.council)
        self.objectives = Objectives(settings, self.scheduler, self.journal)
        self.discord_tools = DiscordTools(self.catalog)
        self.media = Media(self.runtime)
        self.notices = Notices(self.runtime)
        skills.register(self.catalog)
        self.research = Research(self.catalog)
        self.artifacts = Artifacts(self.catalog)
        if settings.deployment == "live":
            for guild in settings.guilds.values():
                if set(guild.tools) - self.catalog.tools.keys():
                    raise Blocked("unknown_capability")

    async def open(self, *, create: bool = False) -> None:
        await self.store.open(create=create, mode=self.settings.deployment)
        try:
            await self.artifacts.initialize(create)
        except BaseException:
            await self.store.close()
            raise

    async def close(self) -> None:
        await self.store.close()

    async def tick(self) -> None:
        await self.scheduler.tick()
        await asyncio.gather(
            self.attention.run_one(),
            *(self.queue.run_one() for _ in range(self.settings.limits.workers)),
        )
