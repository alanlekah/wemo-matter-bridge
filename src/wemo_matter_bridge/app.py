"""The HTTP API."""

import asyncio
import os
from collections.abc import AsyncIterator, Callable, Iterable
from contextlib import asynccontextmanager, suppress
from secrets import compare_digest
from typing import Annotated, Any

import pywemo
from fastapi import Depends, FastAPI, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from .registry import CommandFailed, DeviceNotFound, DiscoveryFailed, Plug, Registry, discover_wemo


def create_app(discover: Callable[[], Iterable[pywemo.WeMoDevice]] = discover_wemo) -> FastAPI:
    """Build the app. Tests pass their own `discover` to supply fake devices."""
    token = os.environ.get("WEMO_BRIDGE_TOKEN")
    registry = Registry(discover)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        # The network may not be ready at boot. Start anyway: an unknown name triggers discovery later.
        with suppress(DiscoveryFailed):
            await asyncio.to_thread(registry.discover)
        yield

    def require_token(
        credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(HTTPBearer(auto_error=False))],
    ) -> None:
        if not token:
            return
        if not credentials or not compare_digest(credentials.credentials.encode(), token.encode()):
            raise HTTPException(401, "Missing or wrong bearer token", headers={"WWW-Authenticate": "Bearer"})

    app = FastAPI(title="Wemo Matter Bridge", lifespan=lifespan)

    @app.get("/health")
    def health() -> dict[str, Any]:
        return {"status": "ok", "devices": len(registry)}

    @app.get("/devices")
    def list_devices() -> dict[str, Any]:
        return {
            "devices": [
                {**_describe(plug), "state": state, "reachable": state is not None}
                for plug, state in registry.states()
            ]
        }

    @app.get("/discover")
    def discover_devices() -> dict[str, Any]:
        try:
            found = registry.discover()
        except DiscoveryFailed:
            raise HTTPException(502, "Discovery failed. Known devices were kept.") from None
        return {"count": len(found), "devices": [_describe(plug) for plug in found]}

    def switch(name: str, action: str) -> dict[str, Any]:
        try:
            plug, state = registry.switch(name, action)
        except DeviceNotFound as exc:
            raise HTTPException(404, str(exc)) from None
        except CommandFailed as exc:
            raise HTTPException(502, str(exc)) from None
        return {"device": plug.name, "action": action, "state": state}

    @app.post("/device/{name}/on", dependencies=[Depends(require_token)])
    def turn_on(name: str) -> dict[str, Any]:
        return switch(name, "on")

    @app.post("/device/{name}/off", dependencies=[Depends(require_token)])
    def turn_off(name: str) -> dict[str, Any]:
        return switch(name, "off")

    @app.post("/device/{name}/toggle", dependencies=[Depends(require_token)])
    def toggle(name: str) -> dict[str, Any]:
        return switch(name, "toggle")

    return app


def _describe(plug: Plug) -> dict[str, Any]:
    device = plug.device
    return {"name": plug.name, "model": device.model_name, "host": device.host, "port": device.port}
