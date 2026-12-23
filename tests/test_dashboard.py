import secrets

import httpx
import pytest

from src.dga.dashboard import create_dashboard
from src.dga.domain import Scope
from src.dga.queue import enqueue

ORIGIN = "http://127.0.0.1:8790"


@pytest.fixture
def access():
    return {
        "Authorization": "Bearer " + secrets.token_urlsafe(40),
        "Origin": ORIGIN,
        "X-DGA-Control": "1",
    }


def client(app, auth):
    server = create_dashboard(app, auth["Authorization"].split()[1])
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=server), base_url=ORIGIN)


async def test_dashboard_auth_origin_and_sanitization(app, scope, access, direct, provider):
    await app.journal.accept(direct.model_copy(update={"text": "SYNTHETIC-PRIVATE-MARKER"}))
    provider.answers.append({"resolution": "answer", "message": "SYNTHETIC-PRIVATE-ANSWER"})
    await app.queue.run_one()
    async with client(app, access) as http:
        for path in ["/", "/assets/app.js", "/assets/style.css"]:
            response = await http.get(path)
            assert response.status_code == 200
            assert "frame-ancestors 'none'" in response.headers["content-security-policy"]
        assert (await http.get("/api/index")).status_code == 401
        for extra in ({"origin": "https://foreign.invalid"}, {"host": "untrusted.invalid"}):
            assert (
                await http.get(
                    "/api/index", headers={**access, **{k.title(): v for k, v in extra.items()}}
                )
            ).status_code == 403
        result = await http.get("/api/snapshot", params={"scope": scope.key}, headers=access)
        assert result.status_code == 200
        assert result.json()["summary"]["verified"] == 1
        task = result.json()["tasks"][0]["id"]
        details = await http.get(f"/api/tasks/{task}", params={"scope": scope.key}, headers=access)
        assert details.json()["steps"] and details.json()["runs"]
        for leak in (
            "SYNTHETIC-PRIVATE",
            access["Authorization"].split()[1],
            "api_key_env",
            "bot_token_env",
        ):
            assert leak not in result.text + details.text
        for other in ("2:21:A:-", "1:12:A:-", "1:11:B:-", "invalid"):
            assert (
                await http.get(f"/api/tasks/{task}", params={"scope": other}, headers=access)
            ).status_code == 404
        cmd = {"level": "global", "scope": scope.key, "action": "stop"}
        for omitted in ["Origin", "X-DGA-Control", "Authorization"]:
            headers = {k: v for k, v in access.items() if k != omitted}
            assert (await http.post("/api/control", headers=headers, json=cmd)).status_code in {
                401,
                403,
            }
        assert not await app.store.rows("SELECT * FROM controls")
        response = await http.post(
            "/api/control", headers=access, json={**cmd, "invalid": "do-not-echo"}
        )
        assert response.status_code == 400 and "do-not-echo" not in response.text


async def test_dashboard_scoped_control_drain_stop_resume(app, scope, access):
    task = await app.store.write(lambda t: enqueue(t, scope, "scheduled", "test", "test"))
    async with client(app, access) as http:

        async def command(level, action, **extra):
            return await http.post(
                "/api/control",
                headers=access,
                json={"level": level, "action": action, "scope": scope.key, **extra},
            )

        assert (await command("task", "pause", ref=task)).status_code == 200
        assert not await app.queue.run_one()
        assert (await command("task", "resume", ref=task, scope="2:21:A:-")).status_code == 404
        assert (await command("task", "resume", ref=task)).status_code == 200
        assert (await command("global", "drain")).status_code == 200
        assert not await app.queue.run_one()
        assert (await command("global", "stop")).status_code == 200
        assert (await command("agent", "resume")).status_code == 200
        assert not await app.queue.run_one()
        assert (await command("global", "resume")).status_code == 200
        assert (await command("task", "cancel", ref=task)).status_code == 200
        assert not await app.queue.run_one()


async def test_scoped_download_requires_authorized_request(config, tmp_path, build, scope, access):
    config["files"] = {"enabled": True, "root": str(tmp_path / "workspace")}
    app = await build()
    await app.store.write(lambda t: enqueue(t, scope, "scheduled", "file", "test"))
    work = await app.store.write(app.queue.claim)
    file = await app.artifacts.save(work, "slot", "session", "report.md", "md", b"# authorized")
    link = await app.artifacts.export(work, file.data, "export")
    url = "/api/exports/" + link.data["export_id"]
    async with client(app, access) as http:
        assert (await http.get(url, params={"scope": scope.key})).status_code == 401
        wrong = Scope(guild="2", channel="21", agent="A")
        assert (await http.get(url, params={"scope": wrong.key}, headers=access)).status_code == 404
        result = await http.get(url, params={"scope": scope.key}, headers=access)
        assert result.content == b"# authorized"
        assert result.headers["content-disposition"].startswith("attachment")


def test_refuse_short_token(app):
    from src.dga.domain import Blocked

    with pytest.raises(Blocked):
        create_dashboard(app, "short")
