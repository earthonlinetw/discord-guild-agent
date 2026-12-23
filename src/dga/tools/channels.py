"""One declarative workflow for creating a layout and converging it safely."""

from __future__ import annotations

import hashlib
from typing import Annotated, Literal, Self

from pydantic import Field, model_validator

from ..domain import Blocked, Contract, Data, Name, Result, Work, pack, unpack
from ..effects import Action, charge
from ..queue import guard
from ..store import Tx
from .catalog import Catalog, Spec

type ChannelName = Annotated[str, Field(min_length=1, max_length=100, pattern=r"^[^@\r\n/]+$")]
type Tags = Annotated[
    list[Annotated[str, Field(min_length=1, max_length=20)]], Field(max_length=20)
]
TYPES = {"text": 0, "voice": 2, "category": 4, "stage": 13, "forum": 15}


def snapshot(raw: Data) -> Data:
    """Safe fields only. Missing NSFW readback is not the same thing as false."""
    return {
        "id": str(raw["id"]),
        "type": int(raw["type"]),
        "name": raw["name"],
        "parent_id": str(raw["parent_id"]) if raw.get("parent_id") else None,
        "topic": raw.get("topic") or "",
        "nsfw": raw.get("nsfw"),
        "tags": [tag["name"] for tag in raw.get("available_tags", [])],
        "position": raw.get("position"),
        "rate_limit_per_user": raw.get("rate_limit_per_user", 0),
        "bitrate": raw.get("bitrate"),
        "user_limit": raw.get("user_limit"),
    }


def fingerprint(view: Data) -> str:
    # Position can shift when another unrelated resource is created.
    return hashlib.sha256(
        pack({k: v for k, v in sorted(view.items()) if k != "position"}).encode()
    ).hexdigest()


class Node(Contract):
    key: Name
    kind: Literal["category", "text", "forum", "voice", "stage"]
    name: ChannelName
    parent: Name | None = None
    nsfw: bool | None = None
    tags: Tags | None = None
    topic: str | None = Field(default=None, max_length=1024)

    @model_validator(mode="after")
    def valid(self) -> Self:
        if self.kind == "category" and self.parent:
            raise ValueError("nested categories")
        if self.kind not in {"text", "forum"} and (self.nsfw is not None or self.topic is not None):
            raise ValueError("unsupported fields")
        if self.tags is not None and (
            self.kind != "forum" or len(set(self.tags)) != len(self.tags)
        ):
            raise ValueError("unsupported tags")
        return self


class Layout(Contract):
    nodes: list[Node] = Field(min_length=1, max_length=40)
    apply: bool = False

    @model_validator(mode="after")
    def graph(self) -> Self:
        keys = {n.key: n.kind for n in self.nodes}
        if len(keys) != len(self.nodes) or any(
            n.parent and keys.get(n.parent) != "category" for n in self.nodes
        ):
            raise ValueError("missing or duplicate dependency")
        if len({(n.parent, n.name.casefold()) for n in self.nodes}) != len(self.nodes):
            raise ValueError("duplicate names")
        return self


def differences(nodes: list[Data], world: list[Data], bindings: list[Data]) -> list[Data]:
    by_id = {n["id"]: n for n in world}
    slots = {b["slot"]: b for b in bindings}
    steps = []
    for n in sorted(nodes, key=lambda n: n["kind"] != "category"):
        key = n["key"]
        bound = slots.get(key)
        old = by_id.get(bound["resource"]) if bound else None
        parent = slots.get(n["parent"]) if n["parent"] else None
        want = {
            "name": n["name"],
            "type": TYPES[n["kind"]],
            "parent_id": parent["resource"] if parent else None,
            **{k: n[k] for k in ("topic", "nsfw", "tags") if n[k] is not None},
        }
        mode = "create"
        if (
            bound
            and (not old or bound["fingerprint"] != fingerprint(old) or old["type"] != want["type"])
            or any(
                ch["name"].casefold() == n["name"].casefold()
                and ch["parent_id"] == want["parent_id"]
                and ch != old
                and (not n["parent"] or parent)
                for ch in world
            )
        ):
            mode = "conflict"
        elif old:
            mode = (
                "edit"
                if any(old[k] != v for k, v in want.items()) or (n["parent"] and not parent)
                else "unchanged"
            )
        steps.append(
            {
                "key": key,
                "mode": mode,
                "id": old["id"] if old else None,
                "parent": n["parent"],
                "want": want,
                "before": fingerprint(old) if old else None,
            }
        )
    return steps


class LayoutService:
    def __init__(self, catalog: Catalog):
        self.catalog = catalog
        catalog.add(
            Spec(
                "propose_layout",
                "channels",
                "Diff an existing guild layout, optionally apply and verify. Omission never deletes.",
                Layout,
                self.run,
                "mutate",
                timeout=120,
            )
        )

    async def run(self, w: Work, args: Data, slot: str) -> Result:
        s = w.scope
        cfg = self.catalog.settings
        store = self.catalog.store
        effects = self.catalog.effects
        if s.case or "propose_layout" not in cfg.guild(s).tools or not cfg.channel(s).operations:
            raise Blocked("layout_denied")
        origin = w.id + ":" + slot
        prior = await store.read(
            lambda t: t.one(
                "SELECT plan_json FROM layout_runs WHERE origin=? AND scope=?", (origin, s.key)
            )
        )
        if prior:
            steps = unpack(prior["plan_json"])
        else:
            await store.write(lambda t: charge(t, w, effects.queue))
            world = (await effects.transport.query(s, "inventory", {}))["items"]
            bindings = await store.rows("SELECT * FROM layout_bindings WHERE guild=?", (s.guild,))
            steps = differences(args["nodes"], world, bindings)
            ids = {x["id"] for x in steps}
            before = [v for v in world if v["id"] in ids]

            def snapshot_plan(t: Tx) -> None:
                guard(t, w)
                t.run(
                    "INSERT INTO layout_runs VALUES(?,?,?,?,?,?,?)",
                    (origin, s.key, w.id, pack(before), pack(steps), "[]", t.now),
                )
                t.step(w.run, "plan", "layout", origin, targets=len(steps))

            await store.write(snapshot_plan)
        diff = [{"key": x["key"], "mode": x["mode"], "parent": x["parent"]} for x in steps]
        if not args["apply"]:
            return Result("success", "preview", {"diff": diff})
        if any(step["mode"] == "conflict" for step in steps):
            return Result("blocked", "layout_conflict", {"diff": diff})
        if sum(step["mode"] != "unchanged" for step in steps) > cfg.limits.mutations:
            return Result("blocked", "blast_radius", {"diff": diff})
        ids_by_key: dict[str, str] = {}
        report: list[Data] = []
        for step in steps:
            key = step["key"]
            if step["mode"] == "unchanged":
                ids_by_key[key] = step["id"]
                report.append({"key": key, "id": step["id"], "status": "unchanged"})
                continue
            if step["parent"] and step["parent"] not in ids_by_key:
                report.append({"key": key, "status": "dependency_blocked"})
                continue
            want = {**step["want"], "parent_id": ids_by_key.get(step["parent"])}
            params = {"id": step["id"], "desired": want, "expected": step["before"]}
            try:
                result = await effects.perform(
                    w,
                    f"{slot}:{key}",
                    Action("propose_layout", step["id"] or "slot:" + key, params),
                )
            except Blocked as exc:
                result = Result("blocked", exc.code, retry_after=exc.retry_after)
            if not result.ok or not result.verified or not result.data.get("id"):
                report.append({"key": key, "status": result.status, "reason": result.summary})
                if result.retry_after:
                    return Result(
                        "partial",
                        "layout_rate_limited",
                        {"items": report},
                        retry_after=result.retry_after,
                    )
                continue
            resource = str(result.data["id"])
            await store.write(lambda t: charge(t, w, effects.queue))
            view = await effects.transport.query(s, "layout_read", {"channel_id": resource})
            if any(view.get(k) != v for k, v in want.items()):
                report.append({"key": key, "status": "drift"})
                continue

            def bind(t: Tx, logical: str = key, rid: str = resource, observed: Data = view) -> None:
                guard(t, w)
                if not t.run(
                    """INSERT INTO layout_bindings VALUES(?,?,?,?,?) ON CONFLICT(guild,slot)
                       DO UPDATE SET fingerprint=excluded.fingerprint,changed=excluded.changed
                       WHERE resource=excluded.resource""",
                    (s.guild, logical, rid, fingerprint(observed), t.now),
                ):
                    raise Blocked("layout_conflict")

            await store.write(bind)
            ids_by_key[key] = resource
            report.append(
                {"key": key, "status": "verified", "id": resource, "effect": result.effect_id}
            )
        await store.write(
            lambda t: t.run(
                "UPDATE layout_runs SET report_json=? WHERE origin=?", (pack(report), origin)
            )
        )
        ok = len(ids_by_key) == len(steps)
        return Result(
            "success" if ok else "partial",
            "layout_verified" if ok else "layout_incomplete",
            {"items": report, "diff": diff},
            verified=ok,
        )
