import socket

import pytest


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """Tests never leave the machine: a forgotten fake fails here instead of calling YouTube."""
    def blocked(*args, **kwargs):
        pytest.fail(f"a test tried to use the network: {args[-1] if args else kwargs}")

    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket.socket, "connect_ex", blocked)
    monkeypatch.setattr(socket, "getaddrinfo", blocked)
