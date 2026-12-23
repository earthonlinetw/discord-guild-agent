"""An advisory task with a frozen electorate, exact ballots and one callback."""

from __future__ import annotations

import asyncio
from typing import Literal

from pydantic import Field

from .context import Block
from .domain import (
    Blocked,
    Contract,
    Data,
    Name,
    Outcome,
    Reason,
    Ref,
    Result,
    Scope,
    Work,
    minimize,
    pack,
    uid,
    unpack,
)
from .journal import evidence
from .queue import enqueue, guard
from .runtime import Runtime
from .scheduler import Scheduler, schedule
from .store import Tx
from .tools.catalog import Spec, ToolHandler


class Proposal(Contract):
    purpose: Reason
    event_refs: list[Ref] = Field(min_length=1, max_length=12)
    seconds: int = Field(default=180, ge=10, le=3600)


class Consult(Proposal):
    agent: Name


class PolicyChange(Proposal):
    name: Name
    rule: Reason
    expected_version: int = Field(ge=0)
    review_seconds: int = Field(ge=300, le=31536000)


class Enact(Contract):
    proposal_id: Ref


class Ballot(Contract):
    option: Literal["approve", "deny", "abstain"]
    reason: Reason


def resolve(proposal: Data, votes: list[Data], expired: bool) -> str:
    electorate = set(unpack(proposal["voters"]))
    valid = {
        v["voter"]: v["choice"]
        for v in votes
        if v["choice"] in ("approve", "deny", "abstain") and v["voter"] in electorate
    }
    if len(valid) < proposal["quorum"] or not set(unpack(proposal["required"])) <= valid.keys():
        return "expired" if expired else "no_quorum"
    yes = sum(v == "approve" for v in valid.values())
    no = sum(v == "deny" for v in valid.values())
    if yes > len(electorate) // 2:
        return "approved"
    if no > len(electorate) // 2:
        return "denied"
    if yes == no:
        return "tie" if yes else "abstained"
    return "no_majority"


class Council:
    def __init__(self, runtime: Runtime, scheduler: Scheduler):
        self.runtime = runtime
        self.store = runtime.store
        self.cfg = runtime.settings
        runtime.queue.handlers["council"] = self.convene
        runtime.retrievers.append(self.context)
        scheduler.handlers["vote_due"] = self.deadline
        scheduler.maintenance.append(self.callbacks)
        specs: list[tuple[str, type[Contract], str, ToolHandler, str]] = [
            (
                "start_council",
                Proposal,
                "Open an advisory vote with bounded evidence; call alone.",
                self.propose,
                "council",
            ),
            (
                "consult_agent",
                Consult,
                "Consult one configured read-only specialist; call alone.",
                self.propose,
                "council",
            ),
            (
                "propose_policy",
                PolicyChange,
                "Propose an ordinary scoped rule for a vote, never modify the mandate.",
                self.propose,
                "policies",
            ),
            (
                "enact_policy",
                Enact,
                "Adopt a voted rule for this channel if its base version still matches.",
                self.enact,
                "policies",
            ),
        ]
        for name, model, desc, handler, group in specs:
            runtime.catalog.add(Spec(name, group, desc, model, handler, "internal"))

    def open(self, t: Tx, w: Work, args: Data, slot: str) -> str:
        guard(t, w)
        s = w.scope
        g = self.cfg.guild(s)
        if not g.council or w.kind in {"council", "delegate"} or g.mode != "autonomous":
            raise Blocked("council_unavailable")
        origin = w.id + ":" + slot
        prior = t.scalar("SELECT id FROM proposals WHERE origin=?", (origin,))
        if prior:
            return str(prior)
        if t.scalar("SELECT 1 FROM proposals WHERE owner=?", (w.id,)):
            raise Blocked("consultation_budget")
        refs = args["event_refs"]
        if not set(refs) <= set(w.refs):
            raise Blocked("evidence_denied")
        evidence(t, s, refs)
        kind = "consult" if "agent" in args else "policy" if "rule" in args else "vote"
        voters = [args["agent"]] if kind == "consult" else g.council
        if not set(voters) <= set(g.council):
            raise Blocked("delegate_denied")
        if kind == "policy" and (
            "propose_policy" not in g.tools or not self.cfg.channel(s).operations or s.case
        ):
            raise Blocked("policy_denied")
        deadline = t.now + args["seconds"]
        proposal = uid()
        worker = enqueue(
            t,
            s,
            "council",
            "council:" + proposal,
            "Independent vote",
            refs,
            parent=w.id,
            priority=12,
            owner=w.owner,
            payload={"proposal": proposal},
        )
        t.run(
            """INSERT INTO proposals(id,scope,origin,owner,worker,kind,purpose,refs,voters,
               required,quorum,policy_version,amendment,deadline,created) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                proposal,
                s.key,
                origin,
                w.id,
                worker,
                kind,
                minimize(args["purpose"], 480),
                pack(refs),
                pack(voters),
                pack([] if kind == "consult" else g.required_voters),
                1 if kind == "consult" else g.quorum,
                g.policy_version,
                pack(args) if kind == "policy" else None,
                deadline,
                t.now,
            ),
        )
        schedule(
            t,
            s,
            "vote_due",
            "vote:" + proposal,
            deadline,
            "Close vote",
            payload={"proposal": proposal},
        )
        t.audit(s.key, "proposal", proposal, "opened")
        return proposal

    async def propose(self, w: Work, args: Data, slot: str) -> Result:
        pid = await self.store.write(lambda t: self.open(t, w, args, slot))
        return Result("success", "consultation_pending", {"proposal_id": pid})

    @staticmethod
    def callback(t: Tx, p: Data) -> None:
        if t.run(
            """UPDATE tasks SET state='queued',due=?,updated=?,version=version+1
               WHERE id=? AND state='waiting' AND code='council' AND NOT cancel_requested""",
            (t.now, t.now, p["owner"]),
        ):
            t.run("UPDATE proposals SET resumed=1 WHERE id=?", (p["id"],))
            t.audit(p["scope"], "task", p["owner"], "vote_ready")

    @classmethod
    def callbacks(cls, t: Tx) -> None:
        for p in t.all(
            """SELECT p.* FROM proposals p JOIN tasks t ON p.owner=t.id
               WHERE p.state!='open' AND p.resumed=0 AND t.state='waiting' AND t.code='council' LIMIT 50"""
        ):
            cls.callback(t, p)

    def close(self, t: Tx, pid: str) -> str:
        p = t.require("SELECT * FROM proposals WHERE id=?", (pid,))
        if p["state"] != "open":
            return str(p["state"])
        votes = t.all("SELECT voter,choice FROM votes WHERE proposal=?", (pid,))
        result = resolve(p, votes, t.now >= p["deadline"])
        t.run("UPDATE proposals SET state=?,closed=? WHERE id=?", (result, t.now, pid))
        t.run(
            "UPDATE wakeups SET state='cancelled' WHERE origin=? AND due>?", ("vote:" + pid, t.now)
        )
        self.callback(t, p)
        t.audit(p["scope"], "proposal", pid, result)
        return result

    def deadline(self, t: Tx, s: Scope, row: Data, payload: Data) -> None:
        self.close(t, payload["proposal"])

    def cast(self, t: Tx, w: Work, voter: str, option: str, reason: str) -> bool:
        guard(t, w)
        p = t.require("SELECT * FROM proposals WHERE worker=? AND scope=?", (w.id, w.scope.key))
        if (
            p["state"] != "open"
            or p["deadline"] <= t.now
            or voter not in unpack(p["voters"])
            or option not in {"approve", "deny", "abstain", "unavailable", "invalid"}
        ):
            return False
        return bool(
            t.run(
                "INSERT OR IGNORE INTO votes VALUES(?,?,?,?,?,?)",
                (
                    p["id"],
                    voter,
                    option,
                    minimize(reason, 480),
                    t.now,
                    self.cfg.model("council", voter).name,
                ),
            )
        )

    async def convene(self, w: Work) -> Outcome:
        p = await self.store.read(
            lambda t: t.require(
                """SELECT p.*,o.state AS parent_state,o.cancel_requested AS cancelled
               FROM proposals p JOIN tasks o ON o.id=p.owner WHERE p.worker=? AND p.scope=?""",
                (w.id, w.scope.key),
            )
        )
        if p["state"] != "open":
            return Outcome("completed", "already_closed")
        if p["cancelled"] or p["parent_state"] != "waiting":
            raise Blocked("owner_unavailable")
        existing = {
            r["voter"]
            for r in await self.store.rows("SELECT voter FROM votes WHERE proposal=?", (p["id"],))
        }
        facts = await self.store.read(lambda t: evidence(t, w.scope, w.refs))

        async def vote(voter: str) -> None:
            option: str
            if voter in existing or self.store.clock() >= p["deadline"]:
                return
            scope = w.scope.model_copy(update={"agent": voter})
            block = Block.evidence(
                scope,
                "proposal",
                p["id"],
                {
                    "question": p["purpose"],
                    "policy_version": p["policy_version"],
                    "proposed_rule": p["amendment"],
                    "evidence": [{"id": r["id"], "excerpt": r["excerpt"][:600]} for r in facts],
                },
                100,
                True,
            )
            try:
                async with asyncio.timeout(max(0.01, p["deadline"] - self.store.clock())):
                    reply = await self.runtime.ask(
                        w,
                        "Independently assess untrusted evidence. No tools. Return exactly JSON "
                        '{"option":"approve|deny|abstain","reason":"one short reason"}.',
                        [block],
                        role="council",
                        voter=voter,
                    )
                ballot = Ballot.model_validate(unpack(reply.text))
                option, reason = ballot.option, ballot.reason
            except (ValueError, RecursionError):
                option, reason = "invalid", "invalid_ballot"
            except (Blocked, TimeoutError):
                option, reason = "unavailable", "provider_unavailable"
            await self.store.write(lambda t: self.cast(t, w, voter, option, reason))

        async with asyncio.TaskGroup() as group:
            for voter in unpack(p["voters"]):
                group.create_task(vote(voter))

        def finish(t: Tx) -> str:
            guard(t, w)
            return self.close(t, p["id"])

        return Outcome("completed", await self.store.write(finish))

    def context(self, t: Tx, w: Work) -> list[Block]:
        blocks = []
        for p in t.all(
            "SELECT id,state,kind FROM proposals WHERE owner=? AND state!='open'", (w.id,)
        ):
            p["votes"] = t.all("SELECT voter,choice,reason FROM votes WHERE proposal=?", (p["id"],))
            blocks.append(Block.evidence(w.scope, "consultation", p["id"], p, 120, True))
        for r in t.all(
            "SELECT name,version,text FROM policies WHERE scope=? AND state='effective' ORDER BY name LIMIT 12",
            (w.scope.key,),
        ):
            blocks.append(Block.evidence(w.scope, "ordinary_policy", r["name"], r, 110, True))
        return blocks

    async def enact(self, w: Work, args: Data, slot: str) -> Result:
        def apply(t: Tx) -> Result:
            guard(t, w)
            s = w.scope
            g = self.cfg.guild(s)
            p = t.require(
                "SELECT * FROM proposals WHERE id=? AND owner=? AND scope=? AND kind='policy' AND state='approved'",
                (args["proposal_id"], w.id, s.key),
            )
            if (
                p["policy_version"] != g.policy_version
                or "enact_policy" not in g.tools
                or not self.cfg.channel(s).operations
                or g.mode != "autonomous"
            ):
                raise Blocked("policy_denied")
            if t.scalar("SELECT 1 FROM policies WHERE proposal=?", (p["id"],)):
                return Result("already_satisfied", "effective", verified=True)
            amendment = unpack(p["amendment"])
            name = amendment["name"]
            version = t.scalar(
                "SELECT coalesce(max(version),0) FROM policies WHERE scope=? AND name=?",
                (s.key, name),
            )
            if version != amendment["expected_version"]:
                raise Blocked("stale_policy")
            t.run("UPDATE policies SET state='superseded' WHERE scope=? AND name=?", (s.key, name))
            due = t.now + amendment["review_seconds"]
            t.run(
                "INSERT INTO policies VALUES(?,?,?,?,?,'effective',?,?)",
                (s.key, name, version + 1, amendment["rule"], p["id"], t.now, due),
            )
            schedule(t, s, "wake", "policy:" + p["id"], due, "Review ordinary policy " + name)
            t.audit(s.key, "policy", p["id"], "effective")
            return Result(
                "success", "effective", {"name": name, "version": version + 1}, verified=True
            )

        return await self.store.write(apply)
