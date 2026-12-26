import os
import socket

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture(autouse=True)
def connections(monkeypatch, request):
    """Tests must never reach a real device. Only the simulated one on this PC is allowed."""
    attempts = []
    real = socket.socket.connect

    def connect(self, address):
        if request.node.get_closest_marker("loopback") and address[0] == "127.0.0.1":
            return real(self, address)
        attempts.append(address)
        raise AssertionError("a test tried to use the network")

    def blocked(self, *args):
        attempts.append(args)
        raise AssertionError("a test tried to use the network")

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket.socket, "connect_ex", blocked)
    monkeypatch.setattr(socket.socket, "sendto", blocked)
    yield attempts
    if not request.node.get_closest_marker("tries_network"):
        assert attempts == [], "a connection attempt was hidden by the code under test"
