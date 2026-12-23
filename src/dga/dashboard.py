"""A local operator surface. Explicit projections only, never expose the event or turn store."""

from __future__ import annotations

import secrets
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Literal
from urllib.parse import quote

from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from pydantic import ValidationError

from .app import App
from .config import credential
from .domain import Blocked, Contract, Data, Ref, Scope, unpack
from .scheduler import cancel
from .store import Tx

STATIC = Path(__file__).with_name("static")


class Control(Contract):
    scope: str
    level: Literal["global", "guild", "agent", "task", "wake", "watch"]
    action: Literal["stop", "drain", "pause", "resume", "cancel"]
    ref: Ref | None = None


def snapshot(t: Tx, s: Scope) -> Data:
    """Only operator-safe metadata. No message contents, arguments, policy text or file bodies."""
    key = s.key
    prefix = key.rsplit(":", 1)[0] + ":"
    p = (prefix, prefix)
    health = t.all(
        "SELECT target,stopped,draining,generation,changed FROM controls WHERE target IN ('*',?,?)",
        (s.guild, s.guild + ":" + s.agent),
    )
    summary = t.require(
        """SELECT count(*) AS total,coalesce(sum(state='running'),0) AS running,
           coalesce(sum(state IN ('waiting','retry_scheduled','queued')),0) AS pending,
           coalesce(sum(state='blocked'),0) AS blocked,coalesce(sum(state='completed'),0) AS completed,
           min(CASE WHEN state='queued' THEN created END) AS oldest
           FROM tasks WHERE substr(scope,1,length(?))=?""",
        p,
    )
    summary.update(
        t.require(
            """SELECT count(*) AS events,coalesce(sum(state='pending'),0) AS inbox,
           coalesce(sum(state='shed'),0) AS shed,coalesce(sum(state='expired'),0) AS expired
           FROM deliveries WHERE scope=?""",
            (key,),
        )
    )
    summary.update(
        t.require(
            """SELECT count(*) AS runs,coalesce(sum(r.tokens),0) AS tokens,
           coalesce(sum(r.compactions),0) AS compactions,coalesce(sum(r.mutations),0) AS mutations
           FROM runs r JOIN tasks t ON t.id=r.task WHERE substr(t.scope,1,length(?))=?""",
            p,
        )
    )
    summary.update(
        t.require(
            """SELECT coalesce(sum(state IN ('unknown','dispatching')),0) AS uncertain,
           coalesce(sum(state='verified'),0) AS verified FROM effects WHERE substr(scope,1,length(?))=?""",
            p,
        )
    )
    summary.update(
        t.require(
            """SELECT count(*) AS decisions,round(avg(latency_ms)) AS latency,
           coalesce(sum(code!='validated'),0) AS degraded FROM decisions WHERE scope=? AND created>=?""",
            (key, t.now - 3600),
        )
    )
    trend = t.all(
        """SELECT cast((?-e.received)/300 AS integer) AS bucket,count(*) AS events,
           sum(d.purpose='direct') AS direct FROM deliveries d JOIN events e ON e.id=d.event
           WHERE d.scope=? AND e.received>? GROUP BY bucket""",
        (t.now, key, t.now - 3600),
    )
    return {
        "now": t.now,
        "summary": summary,
        "controls": health,
        "trend": trend,
        "tasks": t.all(
            """SELECT id,kind,scope,state,priority,code,held,cancel_requested,attempt,created,due,updated
               FROM tasks WHERE substr(scope,1,length(?))=? ORDER BY updated DESC,rowid DESC LIMIT 80""",
            p,
        ),
        "decisions": t.all(
            """SELECT id,choice,code,reason,created,model,reported,latency_ms,tokens,successor,
               json_array_length(refs) AS count FROM decisions WHERE scope=? ORDER BY created DESC LIMIT 50""",
            (key,),
        ),
        "events": t.all(
            """SELECT e.id,e.kind,e.source,e.event_at,e.received,d.state,d.purpose,d.attempts
               FROM deliveries d JOIN events e ON d.event=e.id WHERE d.scope=? ORDER BY e.seq DESC LIMIT 50""",
            (key,),
        ),
        "wakes": t.all(
            """SELECT id,kind,due,scope,state,priority,fired,task FROM wakeups
               WHERE substr(scope,1,length(?))=? ORDER BY state='scheduled' DESC,due LIMIT 60""",
            p,
        ),
        "watches": t.all(
            "SELECT id,kind,expires,next_at,cancelled FROM watches WHERE scope=? ORDER BY expires DESC LIMIT 30",
            (key,),
        ),
        "effects": t.all(
            """SELECT id,scope,task,kind,code,state,updated,created FROM effects
               WHERE substr(scope,1,length(?))=? ORDER BY updated DESC LIMIT 60""",
            p,
        ),
        "cases": t.all(
            """SELECT id,kind,role_option,phase,decision,execution,attribution,notification,
               policy_version,review_at,updated FROM cases WHERE substr(scope,1,length(?))=?
               ORDER BY updated DESC LIMIT 50""",
            p,
        ),
        "proposals": t.all(
            """SELECT p.id,p.state,p.kind,p.deadline,p.quorum,p.owner,p.worker,p.created,
               p.resumed,p.policy_version,(SELECT count(*) FROM votes WHERE proposal=p.id) AS ballots
               FROM proposals p WHERE substr(p.scope,1,length(?))=? ORDER BY p.created DESC LIMIT 30""",
            p,
        ),
        "votes": t.all(
            """SELECT v.proposal,v.voter,v.choice,v.model,v.created FROM votes v JOIN proposals p ON p.id=v.proposal
               WHERE substr(p.scope,1,length(?))=? ORDER BY v.created DESC LIMIT 60""",
            p,
        ),
        "policies": t.all(
            "SELECT name,version,state,review_at,proposal FROM policies WHERE scope=? ORDER BY created DESC LIMIT 30",
            (key,),
        ),
        "notes": t.all(
            "SELECT kind,count(*) AS count FROM notes WHERE scope=? AND expires>? GROUP BY kind",
            (key, t.now),
        ),
        "files": t.all(
            """SELECT a.id,a.name,a.format,a.version,a.expires,v.size FROM artifacts a
               JOIN artifact_versions v ON v.file=a.id AND v.version=a.version
               WHERE a.source_scope=? AND a.expires>? AND a.deleted IS NULL LIMIT 50""",
            (key, t.now),
        ),
        "exports": t.all(
            """SELECT e.id,e.version,e.expires,a.name FROM exports e JOIN artifacts a ON a.id=e.file
               WHERE e.scope=? AND e.expires>? AND a.deleted IS NULL AND a.expires>?""",
            (key, t.now, t.now),
        ),
        "audit": t.all(
            """SELECT at,kind,ref,code FROM audit WHERE substr(scope,1,length(?))=? OR scope IN ('*',?,?)
               ORDER BY seq DESC LIMIT 80""",
            (*p, s.guild, s.guild + ":" + s.agent),
        ),
        "world": t.all(
            "SELECT kind,count(*) AS count,max(observed) AS observed,sum(stale) AS stale FROM world WHERE guild=? GROUP BY kind",
            (s.guild,),
        ),
    }


def task_view(t: Tx, s: Scope, ref: str) -> Data:
    row = t.require(
        """SELECT id,state,code,scope,session,attempt,kind,generation,created,updated,held,cancel_requested,
           version,due,deadline,lease,json_array_length(refs) AS evidence_count,
           json_array_length(checkpoint,'$.plan.steps') AS plan_steps FROM tasks WHERE scope=? AND id=?""",
        (s.key, ref),
    )
    row["runs"] = t.all(
        """SELECT id,generation,model,started,ended,state,code,tokens,requests,mutations,compactions
           FROM runs WHERE task=? ORDER BY generation DESC""",
        (ref,),
    )
    steps = t.all(
        """SELECT s.run,s.at,s.phase,s.code,s.ref,s.metrics FROM steps s JOIN runs r ON r.id=s.run
           WHERE r.task=? ORDER BY s.seq DESC LIMIT 150""",
        (ref,),
    )
    for step in steps:
        metrics = unpack(step["metrics"])
        step["metrics"] = {
            k: v
            for k, v in metrics.items()
            if k
            in {
                "estimate",
                "include",
                "omit",
                "schemas",
                "model",
                "reported",
                "prompt",
                "completion",
                "verified",
                "effect",
                "targets",
                "name",
            }
        }
    row["steps"] = steps
    return row


def create_dashboard(app: App, token: str | None = None) -> FastAPI:
    cfg = app.settings
    secret = credential(cfg.dashboard.token_env) if token is None else token
    if not secret.isascii() or len(secret) < 32 or any(c.isspace() for c in secret):
        raise Blocked("dashboard_credential_required")
    expected = ("Bearer " + secret).encode()
    server = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    hosts = {f"{h}:{cfg.dashboard.port}" for h in ("127.0.0.1", "localhost")}

    def authorize(raw: str) -> Scope:
        try:
            s = Scope.parse(raw)
            cfg.guild(s)
            return s
        except (ValueError, ValidationError, Blocked):
            raise Blocked("not_found") from None

    @server.middleware("http")
    async def protect(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        host = request.headers.get("host", "")
        origin = request.headers.get("origin")
        if host not in hosts or (origin is not None and origin != "http://" + host):
            return JSONResponse({"error": "forbidden"}, status_code=403)
        if request.url.path.startswith("/api/"):
            if not secrets.compare_digest(
                request.headers.get("authorization", "").encode(), expected
            ):
                return JSONResponse({"error": "unauthorized"}, status_code=401)
            if request.method != "GET" and (
                request.headers.get("x-dga-control") != "1"
                or origin != "http://" + host
                or request.headers.get("content-type", "").split(";")[0] != "application/json"
            ):
                return JSONResponse({"error": "forbidden"}, status_code=403)
        response = await call_next(request)
        response.headers.update(
            {
                "Cache-Control": "no-store",
                "X-Frame-Options": "DENY",
                "X-Content-Type-Options": "nosniff",
                "Referrer-Policy": "no-referrer",
                "Content-Security-Policy": "default-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
            }
        )
        return response

    @server.exception_handler(Blocked)
    async def denied(request: Request, error: Blocked) -> JSONResponse:
        return JSONResponse({"error": "not_available"}, status_code=404)

    @server.exception_handler(RequestValidationError)
    async def invalid(request: Request, error: RequestValidationError) -> JSONResponse:
        return JSONResponse({"error": "invalid_request"}, status_code=400)

    @server.get("/")
    async def home() -> FileResponse:
        return FileResponse(STATIC / "index.html")

    @server.get("/assets/{file}")
    async def asset(file: Literal["app.js", "style.css"]) -> FileResponse:
        return FileResponse(
            STATIC / file, media_type="text/css" if file.endswith(".css") else "text/javascript"
        )

    @server.get("/api/index")
    async def index() -> Data:
        return {
            "deployment": cfg.deployment,
            "timezone": cfg.timezone,
            "guilds": [
                {
                    "id": gid,
                    "name": g.label or gid,
                    "agents": g.agents,
                    "channels": [
                        {"id": cid, "name": c.label or cid} for cid, c in g.channels.items()
                    ],
                }
                for gid, g in cfg.guilds.items()
            ],
        }

    @server.get("/api/snapshot")
    async def view(scope: str) -> Data:
        s = authorize(scope)
        if s.case:
            raise Blocked("not_found")
        g = cfg.guild(s)
        info = await app.store.read(lambda t: snapshot(t, s))
        info["models"] = [
            {
                "role": role,
                "configured": cfg.model(role, s.agent).name,
                **app.models.health.get(f"{role}:{s.agent}", {"status": "unknown"}),
            }
            for role in cfg.models
        ]
        info["config"] = {
            "mode": g.mode,
            "policy_version": g.policy_version,
            "armed": s.guild in app.effects.authorized,
            "publish": cfg.channel(s).publish,
            "audience": cfg.audience(s),
            "limits": cfg.limits.model_dump(),
            "files": cfg.files.enabled,
            "scope_bytes": cfg.files.scope_bytes,
            "web": cfg.web.enabled,
            "research": cfg.channel(s).research,
            "council": g.council,
            "role_options": list(g.roles),
        }
        info["tools"] = [
            {
                **spec.descriptor(),
                "configured": spec.name in g.tools
                or spec.core
                or spec.group in {"attention", "memory"}
                or spec.group == "council"
                and bool(g.council)
                or spec.group == "web"
                and cfg.web.enabled
                and cfg.channel(s).research
                or spec.group == "artifacts"
                and cfg.files.enabled,
            }
            for spec in app.catalog.tools.values()
        ]
        return info

    @server.get("/api/tasks/{task}")
    async def detail(task: str, scope: str) -> Data:
        s = authorize(scope)
        return await app.store.read(lambda t: task_view(t, s, task))

    @server.get("/api/exports/{ref}")
    async def download(ref: str, scope: str) -> Response:
        s = authorize(scope)
        if not await app.effects.transport.access(s, ""):
            raise Blocked("not_found")
        name, body = await app.artifacts.download(s, ref)
        return Response(
            body,
            media_type="application/octet-stream",
            headers={"Content-Disposition": "attachment; filename*=UTF-8''" + quote(name)},
        )

    @server.post("/api/control")
    async def control(command: Control) -> Data:
        s = authorize(command.scope)
        action, ref = command.action, command.ref
        targets = {"global": "*", "guild": s.guild, "agent": s.guild + ":" + s.agent}
        if command.level in targets and action in {"stop", "resume", "drain"}:
            target = targets[command.level]
            if action == "drain":
                await app.queue.drain(target)
            else:
                await app.queue.control(target, action == "stop")
        elif command.level == "task" and ref and action in {"cancel", "pause", "resume"}:
            return {"result": await app.queue.manage(s, ref, action)}
        elif command.level == "wake" and ref and action == "cancel":
            await app.store.write(lambda t: cancel(t, s, ref))
        elif command.level == "watch" and ref and action == "cancel":
            if not await app.store.write(
                lambda t: t.run(
                    """UPDATE watches SET cancelled=1,generation=generation+1
                   WHERE id=? AND scope=? AND NOT cancelled""",
                    (ref, s.key),
                )
            ):
                raise Blocked("not_found")
        else:
            raise Blocked("invalid_transition")
        return {"result": action}

    return server
