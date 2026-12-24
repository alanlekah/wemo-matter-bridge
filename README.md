# wemo-matter-bridge

Belkin ended Wemo cloud support in January 2026. The plugs still answer on the home network.

This is a small HTTP service for a Raspberry Pi that finds Wemo plugs on the network and switches them. [Matterbridge](https://github.com/Luligu/matterbridge) calls it, so the plugs show up in Google Home over Matter. No Belkin account or cloud service is involved.

```
Google Home ──Matter──> Matterbridge ──HTTP──> wemo-matter-bridge ──UPnP──> Wemo plugs
                      (Pi, port 5540)           (Pi, port 8080)               (LAN)
```

- **wemo-matter-bridge** (this repo, Python) finds the plugs with [pywemo](https://github.com/pywemo/pywemo) and offers on, off and toggle over HTTP.
- **Matterbridge** (Node.js) is the Matter bridge that Google Home pairs with.
- **[matterbridge-webhooks](https://github.com/Luligu/matterbridge-webhooks)** is the Matterbridge plugin that turns a Matter command into an HTTP request.

## Set up the bridge on a Pi

You need Python 3.11 or newer and a Pi on the same network as the plugs. Run these commands on the Pi:

```bash
sudo apt install git python3-venv
git clone https://github.com/alanlekah/wemo-matter-bridge
cd wemo-matter-bridge
sudo useradd --system --no-create-home --shell /usr/sbin/nologin wemo-bridge
sudo python3 -m venv /opt/wemo-matter-bridge
sudo /opt/wemo-matter-bridge/bin/pip install --extra-index-url https://www.piwheels.org/simple .
sudo cp deploy/wemo-matter-bridge.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now wemo-matter-bridge
```

[piwheels](https://www.piwheels.org) matters on a 32-bit system (armv7, for example a Pi 3). PyPI has no 32-bit ARM build of `cffi`, which pywemo needs, so without piwheels pip has to compile it.

Do not run the bridge in rootless Docker. Multicast discovery does not work there.

Check that it found your plugs, then switch one:

```bash
curl http://127.0.0.1:8080/devices
curl -X POST http://127.0.0.1:8080/device/fan/on
```

With two fake plugs from the tests, one of them offline, the replies are:

```
{"devices":[{"name":"Fan","model":"Socket","host":"A0001.test","port":49153,"state":0,"reachable":true},{"name":"Lamp","model":"Socket","host":"A0002.test","port":49153,"state":null,"reachable":false}]}
{"device":"Fan","action":"on","state":1}
```

If a plug is missing, look at `journalctl -u wemo-matter-bridge` and search again with `curl http://127.0.0.1:8080/discover`.

## Set up Matterbridge

1. Install Node.js. Matterbridge 3.11 needs version 22.13 or newer, 24 or 26. On a 32-bit Pi use 22, because nodejs.org has no armv7 builds of the later ones.
2. Follow steps 1 and 2 of the Matterbridge guide for [running as its own user](https://github.com/Luligu/matterbridge/blob/main/README-SERVICE-OPT.md). They create the `matterbridge` user and install Matterbridge in `/opt/matterbridge`.
3. Use the unit from this repo instead of the one in step 3 of that guide:

   ```bash
   sudo cp deploy/matterbridge.service /etc/systemd/system/
   sudo systemctl daemon-reload
   sudo systemctl enable --now matterbridge
   ```

4. Open port 8283 of the Pi in a browser. Set a password in the settings, since this page is open to your whole network. Then install the `matterbridge-webhooks` plugin.
5. In the plugin config, add one entry under "Outlets" for each plug:

   | Name | onUrl | offUrl |
   |------|-------|--------|
   | Fan | `POST#http://127.0.0.1:8080/device/fan/on` | `POST#http://127.0.0.1:8080/device/fan/off` |

   Write a space in a plug name as `%20`, for example `/device/living%20room/on`.
6. Restart Matterbridge. In Google Home, add a Matter device and scan the QR code from the Matterbridge page.

## API

| Method | Path | What it does |
|--------|------|--------------|
| GET | `/health` | Says the service is running and how many devices it knows. Does not contact them. |
| GET | `/devices` | Lists the known devices and asks each one for its state. |
| GET | `/discover` | Searches the network and lists the devices that answered. Returns 502 if the search failed. |
| POST | `/device/{name}/on` | Turns a plug on. |
| POST | `/device/{name}/off` | Turns a plug off. |
| POST | `/device/{name}/toggle` | Reads the real state of a plug, then switches it to the other one. |

- Names ignore upper and lower case.
- `state` is 0 for off and 1 for on. Insight plugs also report 8 when they are on but the load is idle.
- A device that does not answer within 5 seconds has `"state": null` and `"reachable": false`.
- An unknown name returns 404. It also starts a new search, at most once every 30 seconds.
- A command that fails returns 502 with a short message. The details are in the log.
- A `/discover` result with a count of 0 can also mean that the network is down, because pywemo does not always report that as an error.
- A known device stays in the list until the service restarts, even if a later search does not find it.
- If two devices have the same name, the later one gets the last four characters of its serial number, for example `Lamp-2222`.

## Security

This is for a home network only. Never expose it to the internet, and do not forward a port to it.

By default the service listens on 127.0.0.1, so only programs on the Pi can use it. That is all Matterbridge needs.

If you change `--host` so that other machines can reach it, set `WEMO_BRIDGE_TOKEN` too. POST requests then need the header `Authorization: Bearer <token>`. GET requests stay open. For the systemd service, put `WEMO_BRIDGE_TOKEN=...` in `/etc/wemo-matter-bridge.env`, make that file readable by root only, and restart the service. Without a token the service logs a warning at startup. There is no TLS, so the token crosses the network as plain text.

Do not set a token if you use matterbridge-webhooks. The plugin cannot send that header, so its commands would fail with 401.

## Limits

- This project is not affiliated with Belkin.
- It works only with models that pywemo supports. Motion sensors and the Wemo Link hub can appear in the list, but they cannot be switched.
- The tests use fake plugs. They do not cover real Wemo hardware, multicast discovery on a real network, a Raspberry Pi, or pairing with Google Home.
- Google Home shows the last command it sent. matterbridge-webhooks does not read the state back, so a press of the button on the plug does not show up there.
- A command to an unplugged device can take more than half a minute to fail, because pywemo first searches for the device again. matterbridge-webhooks stops waiting after 5 seconds.
- Give your plugs different names if you can. Which of two equal names gets the suffix can change after a restart if one of the plugs was offline.
- A plug with a slash in its name cannot be switched.

## Development

You need [uv](https://docs.astral.sh/uv/).

```
$ uv run pytest -q
................................                                         [100%]
32 passed in 1.32s

$ uvx ruff check .
All checks passed!
```

`uv run wemo-matter-bridge` starts the service from a checkout and searches your network:

```
$ uv run wemo-matter-bridge --help
usage: wemo-matter-bridge [-h] [--host HOST] [--port PORT]

Local HTTP control of Belkin Wemo plugs.

options:
  -h, --help   show this help message and exit
  --host HOST  address to listen on (default: 127.0.0.1)
  --port PORT  port to listen on (default: 8080)
```

## License

MIT. See [LICENSE](LICENSE).
