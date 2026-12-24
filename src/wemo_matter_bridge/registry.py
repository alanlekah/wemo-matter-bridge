"""The devices the bridge knows about: discovery, naming and thread-safe access."""

import logging
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from threading import Lock
from time import monotonic

import pywemo
from pywemo.ouimeaux_device.api.service import Action, Session

log = logging.getLogger(__name__)

DEVICE_TIMEOUT = 5.0
"""Seconds to wait for a device's state, or for an earlier request to the same device to finish."""

REDISCOVERY_INTERVAL = 30.0
"""Minimum seconds between discovery runs caused by unknown names."""


class DeviceNotFound(Exception):
    """No known device has the requested name."""


class CommandFailed(Exception):
    """The device did not carry out a command."""


class DiscoveryFailed(Exception):
    """Discovery raised an error. The known devices are unchanged."""


def discover_wemo() -> list[pywemo.WeMoDevice]:
    """Find Wemo devices on the local network."""
    # With its default settings pywemo retries an unplugged device for several minutes. That is far longer
    # than a caller waits, and a late retry could switch a plug long after the request was given up on.
    # Two attempts are kept because pywemo looks for the device's new port between them.
    Session.retries = 1
    Action.max_rediscovery_attempts = 2
    return pywemo.discover_devices()


@dataclass(frozen=True)
class Plug:
    """A Wemo device under the name the API uses for it."""

    name: str
    device: pywemo.WeMoDevice
    lock: Lock

    @contextmanager
    def exclusive(self) -> Iterator[pywemo.WeMoDevice]:
        """Use the device while no other request does."""
        # Giving up, rather than queueing, stops old commands from piling up behind an offline plug.
        if not self.lock.acquire(timeout=DEVICE_TIMEOUT):
            raise TimeoutError("still busy with an earlier request")
        try:
            yield self.device
        finally:
            self.lock.release()

    def read_state(self) -> int | None:
        """Ask the device for its state. None means it could not be reached."""
        try:
            with self.exclusive() as device:
                # Without force_update pywemo returns the last state it saw, even for an unplugged device.
                return device.get_state(force_update=True)
        except Exception as exc:  # pywemo also lets XML and parsing errors through
            log.warning("Could not read the state of '%s': %r", self.name, exc)
            return None


class Registry:
    def __init__(self, discover: Callable[[], Iterable[pywemo.WeMoDevice]]) -> None:
        self._discover = discover
        self._discovery_lock = Lock()
        self._next_rediscovery = 0.0
        # Keyed by lowercase name. Replaced as a whole and never edited, so reading it needs no lock.
        self._plugs: dict[str, Plug] = {}

    def __len__(self) -> int:
        return len(self._plugs)

    def discover(self) -> list[Plug]:
        """Search the network and return the devices that answered."""
        with self._discovery_lock:
            return self._run_discovery()

    def states(self) -> list[tuple[Plug, int | None]]:
        """Read every device at the same time, so that a slow one does not hold up the rest."""
        plugs = list(self._plugs.values())
        if not plugs:
            return []
        pool = ThreadPoolExecutor(max_workers=len(plugs))
        reads = [pool.submit(plug.read_state) for plug in plugs]
        wait(reads, timeout=DEVICE_TIMEOUT)
        pool.shutdown(wait=False)
        states = [read.result() if read.done() else None for read in reads]
        return list(zip(plugs, states, strict=True))

    def switch(self, name: str, action: str) -> tuple[Plug, int]:
        """Run "on", "off" or "toggle" and return the device with its new state."""
        plug = self._find(name)
        try:
            with plug.exclusive() as device:
                # pywemo's own toggle() trusts its cached state, which is wrong after a button press.
                turn_on = not device.get_state(force_update=True) if action == "toggle" else action == "on"
                if turn_on:
                    device.on()
                else:
                    device.off()
                return plug, device.get_state()
        except Exception as exc:  # pywemo also lets XML and parsing errors through
            log.warning("Command '%s' failed for '%s': %r", action, plug.name, exc)
            raise CommandFailed(f"'{plug.name}' did not respond to '{action}'") from exc

    def _find(self, name: str) -> Plug:
        key = name.lower()
        if key not in self._plugs:
            with self._discovery_lock:
                # Check again: another request may have found the device while this one waited for the lock.
                if key not in self._plugs and monotonic() >= self._next_rediscovery:
                    self._next_rediscovery = monotonic() + REDISCOVERY_INTERVAL
                    with suppress(DiscoveryFailed):
                        self._run_discovery()
        plugs = self._plugs
        if key not in plugs:
            known = ", ".join(plug.name for plug in plugs.values()) or "none"
            raise DeviceNotFound(f"Device '{name}' not found. Known devices: {known}")
        return plugs[key]

    def _run_discovery(self) -> list[Plug]:
        try:
            found = {device.udn: device for device in self._discover()}
        except Exception as exc:
            log.warning("Discovery failed, keeping %d known device(s): %r", len(self), exc)
            raise DiscoveryFailed from exc

        # Devices that did not answer are kept. Discovery uses UDP, so a missing answer proves nothing, and
        # pywemo returns an empty list instead of raising when the network is down.
        known = {plug.device.udn: plug for plug in self._plugs.values()}
        # Known devices go first and new ones are sorted, so names do not depend on who answered first.
        new = sorted(found.keys() - known.keys(), key=lambda udn: found[udn].serial_number)
        plugs: dict[str, Plug] = {}
        for udn in [*known, *new]:
            device = found[udn] if udn in found else known[udn].device
            # Keeping the lock covers a command that is still running on the previous device object.
            lock = known[udn].lock if udn in known else Lock()
            name = _unique_name(device, plugs)
            plugs[name.lower()] = Plug(name, device, lock)
        self._plugs = plugs

        log.info("Discovery found %d device(s), %d known", len(found), len(plugs))
        return [plug for plug in plugs.values() if plug.device.udn in found]


def _unique_name(device: pywemo.WeMoDevice, taken: dict[str, Plug]) -> str:
    for name in (device.name, f"{device.name}-{device.serial_number[-4:]}"):
        if name.lower() not in taken:
            return name
    return f"{device.name}-{device.udn}"  # long, but always unique
