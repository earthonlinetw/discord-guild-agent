"""No implicit provider substitution or unbounded SDK retries."""

from __future__ import annotations

import asyncio
import math
import re
import time
from dataclasses import dataclass
from typing import Protocol

import httpx

from .config import Model, Settings, credential
from .context import Request
from .domain import Blocked, Clock, Data, Role, minimize, uid, unpack


@dataclass(frozen=True, slots=True)
class Reply:
    text: str = ""
    calls: tuple[Data, ...] = ()
    reported_model: str = ""
    prompt: int = 0
    completion: int = 0


class Provider(Protocol):
    external: bool

    async def complete(self, role: Role, model: Model, request: Request) -> Reply: ...


def normalize(data: Data) -> Reply:
    try:
        choice = data["choices"][0]
        message = choice["message"]
        if choice.get("finish_reason") not in {"stop", "tool_calls"} or message.get("refusal"):
            raise Blocked("incomplete_model_output")
        calls: list[Data] = []
        seen = set()
        for item in message.get("tool_calls") or []:
            fn = item.get("function") or {}
            name = fn.get("name", "")
            cid = item.get("id", "")
            args = fn.get("arguments", "")
            if (
                not isinstance(args, str)
                or len(args) > 32768
                or not isinstance(cid, str)
                or not re.fullmatch(r"[A-Za-z0-9._-]{1,128}", cid)
                or cid in seen
                or not isinstance(name, str)
                or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", name)
                or item.get("type") != "function"
            ):
                cid, name, args = uid(), "invalid_call", "{}"
            seen.add(cid)
            calls.append(
                {
                    "id": cid,
                    "type": "function",
                    "function": {"name": name, "arguments": minimize(args, 32768)},
                }
            )
        if len(calls) > 32:
            raise Blocked("too_many_calls")
        text = message.get("content") or ""
        if not isinstance(text, str) or not (calls or text.strip()):
            raise Blocked("empty_model_output")
        usage = data.get("usage") or {}
        model = data.get("model") or ""
        if not isinstance(model, str) or not re.fullmatch(r"[\w.:/@-]{0,160}", model):
            model = ""
        return Reply(
            minimize(text, 32768),
            tuple(calls),
            model,
            max(0, int(usage.get("prompt_tokens", 0))),
            max(0, int(usage.get("completion_tokens", 0))),
        )
    except (IndexError, KeyError, AttributeError, ValueError, TypeError):
        raise Blocked("invalid_model_output") from None


def retry_seconds(value: str | None, default: float = 2) -> float:
    try:
        delay = float(value or default)
        if math.isfinite(delay) and delay > 0:
            return delay
    except ValueError:
        pass
    return default


class ChatCompletions:
    """A separately configured OpenAI-compatible /chat/completions endpoint per role."""

    external = True

    def __init__(self, transport: httpx.AsyncBaseTransport | None = None):
        self.transport = transport

    async def complete(self, role: Role, model: Model, request: Request) -> Reply:
        if not model.endpoint:
            raise Blocked("model_unconfigured")
        payload = {**request.payload(), "model": model.name, model.output_parameter: model.output}
        if model.json_mode:
            payload["response_format"] = {"type": "json_object"}
        headers = {"accept-encoding": "identity"}
        if model.api_key_env:
            headers["Authorization"] = "Bearer " + credential(model.api_key_env)
        async with (
            httpx.AsyncClient(
                transport=self.transport,
                timeout=model.timeout,
                trust_env=False,
                follow_redirects=False,
            ) as client,
            client.stream(
                "POST",
                model.endpoint.rstrip("/") + "/chat/completions",
                json=payload,
                headers=headers,
            ) as response,
        ):
            if response.status_code == 429 or response.status_code >= 500:
                raise Blocked("provider_busy", retry_seconds(response.headers.get("retry-after")))
            if response.status_code != 200:
                raise Blocked("provider_rejected")
            body = bytearray()
            async for chunk in response.aiter_bytes(65536):
                body.extend(chunk)
                if len(body) > 2_000_000:
                    raise Blocked("model_output_too_large")
        try:
            return normalize(unpack(body.decode()))
        except (ValueError, RecursionError):
            raise Blocked("invalid_model_output") from None


class Models:
    def __init__(self, settings: Settings, provider: Provider, clock: Clock = time.time):
        self.settings = settings
        self.provider = provider
        self.clock = clock
        self._limits: dict[tuple[str, str, str], asyncio.Semaphore] = {}
        self._backoff: dict[tuple[str, str, str], float] = {}
        self.correction: dict[tuple[str, str], float] = {}
        self.health: dict[str, Data] = {}

    async def infer(self, role: Role, request: Request) -> Reply:
        scope = request.scope
        model = self.settings.model(role, scope.agent)
        if self.provider.external and (
            (self.settings.deployment != "live" and not self.settings.local_shadow_inference)
            or self.settings.audience(scope) not in model.data
        ):
            raise Blocked("provider_data_denied")
        if role != "main" and request.tools:
            raise Blocked("model_role_denied")
        if request.estimate + model.output > model.window:
            raise Blocked("context_budget")
        key = (role, model.endpoint, model.name)
        status_id = f"{role}:{scope.agent}"
        start = time.monotonic()
        try:
            async with self._limits.setdefault(key, asyncio.Semaphore(model.concurrency)):
                remaining = self._backoff.get(key, 0) - self.clock()
                if remaining > 0:
                    raise Blocked("provider_busy", remaining)
                async with asyncio.timeout(model.timeout):
                    reply = await self.provider.complete(role, model, request)
            if not reply.text.strip() and not reply.calls:
                raise Blocked("empty_model_output")
            if role != "main" and reply.calls:
                raise Blocked("unexpected_tool_request")
        except (TimeoutError, httpx.HTTPError, Blocked) as exc:
            err = exc if isinstance(exc, Blocked) else Blocked("provider_unavailable", 2)
            self.health[status_id] = {"model": model.name, "status": err.code}
            if err.retry_after:
                self._backoff[key] = self.clock() + err.retry_after
            raise err from None
        self.health[status_id] = {
            "model": model.name,
            "reported": reply.reported_model or None,
            "status": "ok",
            "latency_ms": round((time.monotonic() - start) * 1000),
        }
        if (model.require_reported_model and not reply.reported_model) or (
            reply.reported_model
            and reply.reported_model not in {model.name, *model.accepted_aliases}
        ):
            self.health[status_id]["status"] = "model_identity_mismatch"
            raise Blocked("model_identity_mismatch")
        if reply.prompt > request.estimate:
            self.correction[(role, scope.agent)] = max(
                self.correction.get((role, scope.agent), 1), reply.prompt / request.estimate
            )
        return reply
