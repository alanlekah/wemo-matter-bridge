import logging

import pytest

from wemo_matter_bridge import cli


@pytest.fixture
def served(monkeypatch):
    calls = []
    monkeypatch.setattr(cli.uvicorn, "run", lambda app, host, port: calls.append((host, port)))
    return calls


def warnings(caplog):
    return [record.message for record in caplog.records if record.levelno == logging.WARNING]


def test_listens_on_loopback_by_default(served, caplog):
    cli.main([])
    assert served == [("127.0.0.1", 8080)]
    assert warnings(caplog) == []


@pytest.mark.parametrize("host", ["127.0.0.1", "::1", "localhost"])
def test_loopback_needs_no_token(served, caplog, host):
    cli.main(["--host", host, "--port", "9000"])
    assert served == [(host, 9000)]
    assert warnings(caplog) == []


@pytest.mark.parametrize("host", ["0.0.0.0", "::", "pi.test"])
def test_warns_once_when_open_to_the_network_without_a_token(served, caplog, monkeypatch, host):
    cli.main(["--host", host])
    assert len(warnings(caplog)) == 1
    assert "WEMO_BRIDGE_TOKEN" in warnings(caplog)[0]

    caplog.clear()
    monkeypatch.setenv("WEMO_BRIDGE_TOKEN", "test-token")
    cli.main(["--host", host])
    assert warnings(caplog) == []
