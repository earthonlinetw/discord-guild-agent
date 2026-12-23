"""All tests are offline, including ones that construct real adapter objects."""

import socket
import sys

import pytest

from src.dga.app import App
from src.dga.config import Settings
from src.dga.domain import Event, Scope
from src.dga.simulation import Clock, Scripted, SimDiscord


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    connect = socket.socket.connect

    def blocked(*args, **kwargs):
        raise AssertionError("network access is forbidden in the offline suite")

    def local_pair(sock, address):
        # Windows implements asyncio's socketpair in Python via loopback TCP.
        if sys._getframe(1).f_code.co_name == "_fallback_socketpair":
            return connect(sock, address)
        blocked()

    monkeypatch.setattr(socket.socket, "connect", local_pair)
    monkeypatch.setattr(socket.socket, "connect_ex", blocked)
    monkeypatch.setattr(socket, "getaddrinfo", blocked)


@pytest.fixture
def scope():
    return Scope(guild="1", channel="11", agent="A")


@pytest.fixture
def direct(scope):
    return Event(
        scope=scope,
        kind="message.created",
        source_key="31",
        actor="7",
        text="你好",
        message_id="31",
        direct=True,
        at=1800000000,
    )


@pytest.fixture
def config(tmp_path):
    return {
        "database": str(tmp_path / "private.db"),
        "agents": {"A": {}, "B": {}, "C": {}},
        "models": {
            "main": {"name": "fixture-main"},
            "decision": {"name": "fixture-decision", "output": 512},
            "council": {"name": "fixture-council"},
        },
        "guilds": {
            k: {
                "primary": "A",
                "agents": ["A", "B", "C"],
                "operators": ["99"],
                "channels": {
                    c: {"audience": "public", "publish": True, "content": True}
                    for c in (k + "1", k + "2")
                },
            }
            for k in ("1", "2")
        },
        "limits": {"direct_window": 0.0, "seconds": 10, "lease": 12},
    }


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def discord():
    return SimDiscord()


@pytest.fixture
def provider():
    return Scripted()


@pytest.fixture
async def build(config, clock, discord, provider):
    apps = []

    async def make():
        app = App(Settings.model_validate(config), discord, provider, clock)
        await app.open(create=True)
        apps.append(app)
        return app

    yield make
    for app in apps:
        await app.close()


@pytest.fixture
async def app(build):
    return await build()
