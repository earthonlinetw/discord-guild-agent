"""Immutable provider requests built from complete scoped blocks."""

from __future__ import annotations

from dataclasses import dataclass

from .config import Model
from .domain import Blocked, Data, Scope, pack, unpack


@dataclass(frozen=True, slots=True)
class Block:
    scope: Scope
    layer: str
    source: str
    messages: tuple[str, ...]
    rank: int
    required: bool = False
    image_reserve: int = 0

    @classmethod
    def evidence(
        cls, scope: Scope, layer: str, source: str, data: object, rank: int, required: bool = False
    ) -> Block:
        return cls(
            scope,
            layer,
            source,
            (
                pack(
                    {
                        "role": "user",
                        "content": pack({"evidence_type": layer, "source": source, "data": data}),
                    }
                ),
            ),
            rank,
            required,
        )

    @classmethod
    def turn(cls, scope: Scope, seq: int, assistant: Data, results: list[Data]) -> Block:
        calls = [c["id"] for c in assistant.get("tool_calls", [])]
        if (
            assistant.get("role") != "assistant"
            or len(set(calls)) != len(calls)
            or any(r.get("role") != "tool" for r in results)
            or calls != [r.get("tool_call_id") for r in results]
        ):
            raise Blocked("incomplete_exchange")
        return cls(scope, "turn", str(seq), tuple(map(pack, [assistant, *results])), 100)


@dataclass(frozen=True, slots=True)
class Request:
    scope: Scope
    messages: tuple[str, ...]
    tools: tuple[str, ...]
    estimate: int
    included: tuple[str, ...]
    omitted: tuple[str, ...]

    def payload(self) -> Data:
        payload = {"messages": [unpack(m) for m in self.messages]}
        if self.tools:
            payload["tools"] = [unpack(t) for t in self.tools]
        return payload


def compile_request(
    scope: Scope,
    model: Model,
    instructions: str,
    blocks: list[Block],
    schemas: list[Data] | None = None,
    *,
    soft: float = 0.75,
    correction: float = 1,
) -> Request:
    """Conservative UTF-8 byte bound including call metadata, schemas and reserve."""
    system = pack({"role": "system", "content": instructions})
    tools = tuple(pack(t) for t in schemas or [])
    limit = model.window - model.output

    def count(value: str) -> int:
        return 12 + int(len(value.encode("utf8")) * max(1, correction))

    used = 80 + count(system) + sum(map(count, tools))
    keep: set[int] = set()
    omitted = []
    order = sorted(
        range(len(blocks)), key=lambda i: (blocks[i].required, blocks[i].rank, i), reverse=True
    )
    if used > limit:
        raise Blocked("schema_budget")
    newest = next((i for i in reversed(range(len(blocks))) if blocks[i].layer == "turn"), None)
    for i in order:
        b = blocks[i]
        if b.scope != scope:
            raise Blocked("scope_mismatch")
        size = b.image_reserve or sum(map(count, b.messages))
        ceiling = limit if b.required or i == newest else int(limit * soft)
        if used + size > ceiling:
            if b.required or i == newest:
                raise Blocked("context_budget")
            omitted.append(f"{b.layer}:{b.source}:budget")
        else:
            keep.add(i)
            used += size
    included = tuple(f"{b.layer}:{b.source}" for i, b in enumerate(blocks) if i in keep)
    messages = (system, *(m for i, b in enumerate(blocks) if i in keep for m in b.messages))
    return Request(scope, messages, tools, used, included, tuple(omitted))
