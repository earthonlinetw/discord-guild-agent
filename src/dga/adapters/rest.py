"""Single-attempt Discord bot HTTP. Public web browsing never uses this client."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from contextlib import suppress
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

import httpx

from ..config import Settings, credential
from ..domain import Blocked, Data, Scope, unpack
from ..effects import Rejected
from ..providers import retry_seconds


@dataclass
class WireBudget:
    remaining: int


budget: ContextVar[WireBudget | None] = ContextVar("wire_budget", default=None)


class DiscordHTTP:
    def __init__(
        self,
        settings: Settings,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        secret: Callable[[str], str] = credential,
    ):
        self.settings = settings
        self.secret = secret
        self._http = httpx.AsyncClient(
            trust_env=False, follow_redirects=False, timeout=10, transport=transport
        )
        self._not_before: dict[str, float] = {}

    async def close(self) -> None:
        await self._http.aclose()

    async def get(
        self, s: Scope, path: str, params: Data | None = None, *, missing: bool = False
    ) -> Any:
        return await self.request(s, "GET", path, params, missing=missing)

    async def request(
        self,
        s: Scope,
        method: str,
        path: str,
        data: Any = None,
        *,
        op: str = "",
        missing: bool = False,
    ) -> Any:
        self.settings.guild(s)
        if (
            self.settings.deployment != "live"
            or s.guild not in self.settings.armed_guilds
            or not (path == "/users/@me/channels" and method == "POST")
            and not path.startswith(
                ("/channels/", "/guilds/", "/invites/", "/webhooks/", "/applications/")
            )
            or any(token in path for token in ("..", "?", "#", "\\", ":", "//"))
            or (method != "GET" and not op)
        ):
            raise Rejected("route_denied")
        persona = self.settings.agents[s.agent]
        if not persona.bot_token_env or not persona.bot_id:
            raise Rejected("bot_unconfigured")
        remaining = self._not_before.get(persona.bot_id, 0) - time.monotonic()
        if remaining > 0:
            raise Rejected("discord_rate_limited", remaining)
        allowance = budget.get()
        if allowance:
            if allowance.remaining <= 0:
                raise Rejected("wire_budget")
            allowance.remaining -= 1
        headers = {
            "Authorization": "Bot " + self.secret(persona.bot_token_env),
            "User-Agent": "DiscordBot (https://github.com/earthonlinetw/discord-guild-agent, 2)",
            "Accept-Encoding": "identity",
        }
        if op:
            headers["X-Audit-Log-Reason"] = quote("dga:" + op, safe="")
        url = "https://discord.com/api/v10" + path
        try:
            async with (
                asyncio.timeout(12),
                self._http.stream(
                    method,
                    url,
                    params=data if method == "GET" else None,
                    json=data if method != "GET" else None,
                    headers=headers,
                ) as response,
            ):
                body = bytearray()
                async for chunk in response.aiter_bytes(65536):
                    body.extend(chunk)
                    if len(body) > 4_000_000:
                        raise Blocked("discord_response_large")
                code = response.status_code
                if response.headers.get("x-ratelimit-remaining") == "0":
                    self._not_before[persona.bot_id] = time.monotonic() + retry_seconds(
                        response.headers.get("x-ratelimit-reset-after")
                    )
                if code == 429:
                    delay = retry_seconds(response.headers.get("retry-after"))
                    with suppress(ValueError, KeyError, TypeError):
                        delay = max(delay, retry_seconds(str(unpack(body.decode())["retry_after"])))
                    self._not_before[persona.bot_id] = time.monotonic() + delay
                    raise Rejected("discord_rate_limited", delay)
                if code == 404 and missing and method == "GET":
                    return None
                if code in {400, 401, 403, 404, 405, 413}:
                    raise Rejected(f"discord_{code}")
                if not 200 <= code < 300:
                    raise Blocked("discord_uncertain", 3)
                return unpack(body.decode()) if body else {}
        except (ValueError, TimeoutError, httpx.HTTPError):
            # A non-idempotent request may have reached Discord. Never reissue here.
            raise Blocked("discord_uncertain", 3) from None
