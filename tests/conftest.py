"""All tests are offline, including ones that construct real adapter objects."""

import socket
import sys

import pytest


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
