import socket
import time
from threading import Lock

import pytest
from fastapi.testclient import TestClient
from pywemo.exceptions import ActionException

from wemo_matter_bridge.app import create_app


class Exclusive:
    """Notices when two threads use the same thing at once."""

    def __init__(self):
        self.overlapped = False
        self._in_use = Lock()

    def use(self):
        if not self._in_use.acquire(blocking=False):
            self.overlapped = True
            return
        time.sleep(0.005)  # long enough for an unprotected second request to collide
        self._in_use.release()


class FakePlug(Exclusive):
    """Stands in for a pywemo Switch, including its habit of caching the last state it saw."""

    model_name = "Socket"
    port = 49153

    def __init__(self, name, serial, offline=False):
        super().__init__()
        self.name = name
        self.serial_number = serial
        self.udn = f"uuid:Socket-1_0-{serial}"
        self.host = f"{serial}.test"
        self.offline = offline
        self.relay = 0  # what the hardware is doing, whoever switched it
        self._cached = None

    def _request(self):
        self.use()
        if self.offline:
            raise ActionException(f"Error communicating with {self.name} after 2 attempts. Giving up.")

    def get_state(self, force_update=False):
        if force_update or self._cached is None:
            self._request()
            self._cached = self.relay
        return self._cached

    def _set(self, state):
        self._request()
        self.relay = self._cached = state

    def on(self):
        self._set(1)

    def off(self):
        self._set(0)


class FakeNetwork(Exclusive):
    """A `discover` function that returns whatever `plugs` holds at the time."""

    def __init__(self, *plugs):
        super().__init__()
        self.plugs = list(plugs)
        self.error = None
        self.runs = 0

    def __call__(self):
        self.runs += 1
        self.use()
        if self.error:
            raise self.error
        return list(self.plugs)


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """Fail any test that tries to reach a real host."""

    def refuse(*args):
        raise AssertionError("tests must not use the network")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket.socket, "sendto", refuse)


@pytest.fixture(autouse=True)
def no_token(monkeypatch):
    monkeypatch.delenv("WEMO_BRIDGE_TOKEN", raising=False)


@pytest.fixture
def start():
    """Start the app with a fake network and return a client for it."""
    clients = []

    def _start(discover):
        client = TestClient(create_app(discover))
        clients.append(client)
        return client.__enter__()

    yield _start
    for client in clients:
        client.__exit__(None, None, None)
