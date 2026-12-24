from concurrent.futures import ThreadPoolExecutor, wait
from threading import Event

import pytest
from conftest import FakeNetwork, FakePlug

from wemo_matter_bridge import registry


def names(client):
    return [device["name"] for device in client.get("/devices").json()["devices"]]


def test_health_counts_known_devices(start):
    client = start(FakeNetwork(FakePlug("Fan", "A0001")))
    assert client.get("/health").json() == {"status": "ok", "devices": 1}


def test_devices_with_one_offline_plug(start):
    fan, lamp = FakePlug("Fan", "A0001"), FakePlug("Lamp", "A0002", offline=True)
    fan.relay = 1
    response = start(FakeNetwork(fan, lamp)).get("/devices")
    assert response.status_code == 200
    assert response.json()["devices"] == [
        {
            "name": "Fan",
            "model": "Socket",
            "host": "A0001.test",
            "port": 49153,
            "state": 1,
            "reachable": True,
        },
        {
            "name": "Lamp",
            "model": "Socket",
            "host": "A0002.test",
            "port": 49153,
            "state": None,
            "reachable": False,
        },
    ]


def test_devices_with_nothing_known(start):
    assert start(FakeNetwork()).get("/devices").json() == {"devices": []}


def test_devices_reports_changes_made_at_the_plug(start):
    fan = FakePlug("Fan", "A0001")
    client = start(FakeNetwork(fan))
    client.post("/device/fan/on")
    fan.relay = 0
    assert client.get("/devices").json()["devices"][0]["state"] == 0
    fan.offline = True
    assert client.get("/devices").json()["devices"][0]["reachable"] is False


def test_devices_does_not_wait_for_a_plug_that_hangs(start, monkeypatch):
    monkeypatch.setattr(registry, "DEVICE_TIMEOUT", 0.2)
    release = Event()
    fan, lamp = FakePlug("Fan", "A0001"), FakePlug("Lamp", "A0002")
    monkeypatch.setattr(fan, "_request", lambda: release.wait(10))
    client = start(FakeNetwork(fan, lamp))
    try:
        devices = client.get("/devices").json()["devices"]
        assert [device["reachable"] for device in devices] == [False, True]
        # The first read still holds the plug, so a command fails instead of queueing behind it.
        # Finding the plug again must not change that.
        client.get("/discover")
        assert client.post("/device/fan/on").status_code == 502
    finally:
        release.set()


def test_commands(start):
    fan = FakePlug("Living Room Fan", "A0001")
    client = start(FakeNetwork(fan))
    for action, state in [("on", 1), ("off", 0), ("toggle", 1), ("toggle", 0)]:
        response = client.post(f"/device/living room FAN/{action}")
        assert response.status_code == 200
        assert response.json() == {"device": "Living Room Fan", "action": action, "state": state}
        assert fan.relay == state


def test_toggle_uses_the_real_state(start):
    fan = FakePlug("Fan", "A0001")
    client = start(FakeNetwork(fan))
    client.post("/device/fan/off")
    fan.relay = 1
    assert client.post("/device/fan/toggle").json()["state"] == 0


@pytest.mark.parametrize("action", ["on", "off", "toggle"])
def test_failed_command_is_a_short_502(start, action):
    client = start(FakeNetwork(FakePlug("Fan", "A0001", offline=True)))
    response = client.post(f"/device/fan/{action}")
    assert response.status_code == 502
    assert response.json() == {"detail": f"'Fan' did not respond to '{action}'"}


def test_discover_adds_and_renames_devices(start):
    network = FakeNetwork(FakePlug("Fan", "A0001"))
    client = start(network)
    network.plugs = [FakePlug("Big Fan", "A0001"), FakePlug("Lamp", "A0002")]
    response = client.get("/discover").json()
    assert response["count"] == 2
    assert response["devices"][0] == {
        "name": "Big Fan",
        "model": "Socket",
        "host": "A0001.test",
        "port": 49153,
    }
    assert names(client) == ["Big Fan", "Lamp"]


def test_failed_discovery_keeps_known_devices(start):
    network = FakeNetwork(FakePlug("Fan", "A0001"))
    client = start(network)
    network.error = OSError("network is down")
    response = client.get("/discover")
    assert response.status_code == 502
    assert response.json() == {"detail": "Discovery failed. Known devices were kept."}
    assert names(client) == ["Fan"]


def test_plug_that_misses_a_discovery_is_kept(start):
    fan, lamp = FakePlug("Fan", "A0001"), FakePlug("Lamp", "A0002")
    network = FakeNetwork(fan, lamp)
    client = start(network)
    network.plugs = [lamp]
    assert client.get("/discover").json()["count"] == 1
    assert names(client) == ["Fan", "Lamp"]


def test_failed_discovery_at_startup_does_not_stop_the_server(start):
    network = FakeNetwork(FakePlug("Fan", "A0001"))
    network.error = OSError("network is down")
    client = start(network)
    assert client.get("/health").json() == {"status": "ok", "devices": 0}
    network.error = None
    assert client.post("/device/fan/on").status_code == 200


def test_duplicate_names_are_all_reachable(start):
    # The last two also share the last four characters of their serial.
    plugs = [FakePlug("Lamp", serial) for serial in ("A1111", "B2222", "C2222")]
    client = start(FakeNetwork(*plugs))
    assert names(client) == ["Lamp", "Lamp-2222", "Lamp-uuid:Socket-1_0-C2222"]
    client.post("/device/lamp-2222/on")
    assert [plug.relay for plug in plugs] == [0, 1, 0]


def test_duplicate_names_do_not_depend_on_answer_order(start):
    first, second = FakePlug("Lamp", "A1111"), FakePlug("Lamp", "B2222")
    network = FakeNetwork(second, first)
    client = start(network)
    assert client.post("/device/lamp/on").status_code == 200
    assert (first.relay, second.relay) == (1, 0)

    # A plug that turns up later must not take over a name that is already in use.
    network.plugs = [FakePlug("Lamp", "00000"), second, first]
    client.get("/discover")
    client.post("/device/lamp/off")
    assert (first.relay, second.relay) == (0, 0)
    assert names(client) == ["Lamp", "Lamp-2222", "Lamp-0000"]


def test_unknown_name_searches_at_most_every_30_seconds(start, monkeypatch):
    now = 1000.0
    monkeypatch.setattr(registry, "monotonic", lambda: now)
    network = FakeNetwork(FakePlug("Fan", "A0001"))
    client = start(network)
    assert network.runs == 1

    response = client.post("/device/lamp/on")
    assert response.status_code == 404
    assert response.json() == {"detail": "Device 'lamp' not found. Known devices: Fan"}
    assert network.runs == 2

    network.plugs.append(FakePlug("Lamp", "A0002"))
    now += 29
    assert client.post("/device/lamp/on").status_code == 404
    assert network.runs == 2

    now += 1
    assert client.post("/device/lamp/on").status_code == 200
    assert network.runs == 3


def test_token_protects_commands_only(start, monkeypatch):
    monkeypatch.setenv("WEMO_BRIDGE_TOKEN", "test-token")
    fan = FakePlug("Fan", "A0001")
    client = start(FakeNetwork(fan))
    for path in ("/health", "/devices", "/discover"):
        assert client.get(path).status_code == 200

    for headers in ({}, {"Authorization": "Bearer wrong"}, {"Authorization": "Basic test-token"}):
        for action in ("on", "off", "toggle"):
            response = client.post(f"/device/fan/{action}", headers=headers)
            assert response.status_code == 401
            assert response.headers["www-authenticate"] == "Bearer"
    assert fan.relay == 0

    response = client.post("/device/fan/on", headers={"Authorization": "Bearer test-token"})
    assert response.status_code == 200
    assert fan.relay == 1


def at_once(count, call):
    with ThreadPoolExecutor(count) as pool:
        return [future.result() for future in [pool.submit(call) for _ in range(count)]]


def test_commands_to_one_plug_do_not_overlap(start):
    fan = FakePlug("Fan", "A0001")
    client = start(FakeNetwork(fan))
    responses = at_once(8, lambda: client.post("/device/fan/toggle"))
    assert [response.status_code for response in responses] == [200] * 8
    assert not fan.overlapped
    assert fan.relay == 0


def test_discoveries_do_not_overlap(start):
    network = FakeNetwork(FakePlug("Fan", "A0001"))
    client = start(network)
    responses = at_once(4, lambda: client.get("/discover"))
    assert [response.json()["count"] for response in responses] == [1] * 4
    assert not network.overlapped


def test_unknown_names_at_once_share_one_search(start):
    network = FakeNetwork()
    client = start(network)
    network.plugs = [FakePlug("Fan", "A0001")]
    responses = at_once(8, lambda: client.post("/device/fan/on"))
    assert [response.status_code for response in responses] == [200] * 8
    assert network.runs == 2


def test_requests_during_a_discovery(start):
    fan, lamp = FakePlug("Fan", "A0001"), FakePlug("Lamp", "A0002")
    network = FakeNetwork(fan)
    client = start(network)
    searching, finish = Event(), Event()

    def slow_answers():
        searching.set()
        assert finish.wait(10)
        yield from (fan, lamp)

    network.plugs = slow_answers()
    with ThreadPoolExecutor(2) as pool:
        search = pool.submit(client.get, "/discover")
        try:
            assert searching.wait(10)
            # Known plugs keep working.
            assert client.post("/device/fan/on").json()["state"] == 1
            assert names(client) == ["Fan"]
            # An unknown name waits for the search that is already running.
            command = pool.submit(client.post, "/device/lamp/on")
            assert not wait([command], timeout=0.1).done
        finally:
            finish.set()
        assert search.result().json()["count"] == 2
        assert command.result().status_code == 200
    assert network.runs == 2
