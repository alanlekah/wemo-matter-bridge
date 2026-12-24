"""Runs the bridge on real pywemo objects, so the fakes in the other tests cannot drift away from pywemo.

Only the HTTP request to the plug is replaced.
"""

from types import SimpleNamespace

import pytest
import pywemo
from pywemo.exceptions import HTTPException
from pywemo.ouimeaux_device.api.service import Session

from wemo_matter_bridge.registry import discover_wemo

SETUP_XML = b"""<?xml version="1.0"?>
<root xmlns="urn:Belkin:device-1-0">
  <device>
    <deviceType>urn:Belkin:device:controllee:1</deviceType>
    <friendlyName>Fan</friendlyName>
    <manufacturer>Belkin International Inc.</manufacturer>
    <modelName>Socket</modelName>
    <serialNumber>A0001</serialNumber>
    <UDN>uuid:Socket-1_0-A0001</UDN>
    <serviceList>
      <service>
        <serviceType>urn:Belkin:service:basicevent:1</serviceType>
        <serviceId>urn:Belkin:serviceId:basicevent1</serviceId>
        <controlURL>/upnp/control/basicevent1</controlURL>
        <eventSubURL>/upnp/event/basicevent1</eventSubURL>
        <SCPDURL>/eventservice.xml</SCPDURL>
      </service>
    </serviceList>
  </device>
</root>"""

SERVICE_XML = b"""<?xml version="1.0"?>
<scpd xmlns="urn:Belkin:service-1-0">
  <actionList>
    <action><name>GetBinaryState</name></action>
    <action><name>SetBinaryState</name></action>
  </actionList>
</scpd>"""

REPLY_XML = """<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/"><s:Body>
<u:Response xmlns:u="urn:Belkin:service:basicevent:1"><BinaryState>{}</BinaryState></u:Response>
</s:Body></s:Envelope>"""


@pytest.fixture
def plug(monkeypatch):
    """The far end of the connection: what a Wemo socket would answer."""
    plug = SimpleNamespace(relay=0, online=True, commands=0)

    def request(session, method, url, body="", **kwargs):
        if method == "POST":
            plug.commands += 1
        if not plug.online:
            raise HTTPException("timed out")
        if url.endswith("/setup.xml"):
            return SimpleNamespace(data=SETUP_XML)
        if url.endswith("/eventservice.xml"):
            return SimpleNamespace(data=SERVICE_XML)
        if "SetBinaryState" in body:
            plug.relay = int("<BinaryState>1<" in body)
        return SimpleNamespace(data=REPLY_XML.format(plug.relay).encode())

    monkeypatch.setattr(Session, "request", request)
    # Looking for a lost plug would send multicast packets.
    monkeypatch.setattr(pywemo.WeMoDevice, "reconnect_with_device", lambda device: None)
    monkeypatch.setattr(
        pywemo, "discover_devices", lambda: [pywemo.Switch("http://plug.test:49153/setup.xml")]
    )
    return plug


def test_bridge_controls_a_pywemo_switch(plug, start):
    client = start(discover_wemo)
    assert client.get("/devices").json()["devices"] == [
        {
            "name": "Fan",
            "model": "Socket",
            "host": "plug.test",
            "port": 49153,
            "state": 0,
            "reachable": True,
        }
    ]
    assert client.post("/device/fan/on").json() == {"device": "Fan", "action": "on", "state": 1}
    assert plug.relay == 1

    plug.relay = 0  # someone pressed the button
    assert client.get("/devices").json()["devices"][0]["state"] == 0
    assert client.post("/device/fan/toggle").json()["state"] == 1
    assert client.post("/device/fan/off").json()["state"] == 0


def test_unplugged_pywemo_switch_fails_after_two_attempts(plug, start):
    client = start(discover_wemo)
    client.post("/device/fan/on")
    plug.online = False
    device = client.get("/devices").json()["devices"][0]
    assert (device["state"], device["reachable"]) == (None, False)

    plug.commands = 0
    response = client.post("/device/fan/off")
    assert response.status_code == 502
    assert response.json() == {"detail": "'Fan' did not respond to 'off'"}
    assert plug.commands == 2


def test_retry_settings_reach_pywemo(plug, start):
    start(discover_wemo)
    assert pywemo.Switch("http://plug.test:49153/setup.xml").session.retries == 1
