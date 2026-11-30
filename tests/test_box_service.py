"""A session launches a sharedbox service and connects a device to it."""

from __future__ import annotations

import asyncio
import subprocess
import sys
from typing import TYPE_CHECKING, Annotated, Any, ClassVar, Protocol

import pytest
from ophyd_async.core import Device, SignalRW, StandardReadable
from ophyd_async.core import StandardReadableFormat as Format

from redsun import (
    AsDevice,
    AsPresenter,
    AsService,
    Declare,
    DeviceMapping,
    DevicesOf,
    Launch,
    Session,
)
from redsun.aio import run_coro
from redsun.device.sharedbox import (
    BoxDeviceConnector,
    BoxDeviceMap,
    BoxDeviceVector,
    ServiceExitedError,
)
from redsun.presenter import DeviceConfiguration
from redsun.utils.devices import device_path
from tests.sdk.helpers import kept_under

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    from redsun.testing import BuildSession

BOX_STAND_IN = "mock_pkg.service.box_stand_in"
BOX_READY = "box stand-in ready"
MAP_STAND_IN = "mock_pkg.service.map_stand_in"
MAP_READY = "map stand-in ready"

NO_SERVICES = """
import sys
from redsun import Session

Session().build().shutdown()
print([m for m in ("sharedbox", "fastcs") if m in sys.modules])
"""


class Detector(Device):
    """A device whose children come from the service's index."""

    exposure: SignalRW[float]

    def __init__(self, prefix: str, name: str = "") -> None:
        super().__init__(name=name, connector=BoxDeviceConnector(prefix))


class BoxApp(Session):
    config: ClassVar[dict[str, Any]] = {"services": {"transport": "sharedbox"}}
    box_service: Annotated[
        AsService, Launch(BOX_STAND_IN, ready=BOX_READY, prefix="BOXSVC")
    ]
    detector: Annotated[AsDevice[Detector], Declare(service="box_service")]


class LaserBlock(Device):
    enable: SignalRW[bool]


class Lasers(BoxDeviceVector[LaserBlock]):
    off_after_run: SignalRW[bool]


class SessionBoard(StandardReadable):
    """A device reading two parts of its service by key."""

    detector: Annotated[BoxDeviceMap[Device], Format.CHILD]
    lasers: Annotated[Lasers, Format.CHILD]

    def __init__(self, prefix: str, name: str = "") -> None:
        super().__init__(
            name=name, connector=BoxDeviceConnector(prefix, declared_only=True)
        )


class HasDetector(Protocol):
    @property
    def detector(self) -> Mapping[str, Device]: ...


class MapRecorder:
    """Presenter keeping what the session answered about devices."""

    def __init__(
        self,
        name: str,
        *,
        devices: DeviceMapping,
        detectors: DevicesOf[HasDetector],
    ) -> None:
        self.name = name
        self.devices = devices
        self.detectors = detectors


class MapApp(Session):
    config: ClassVar[dict[str, Any]] = {"services": {"transport": "sharedbox"}}
    map_service: Annotated[
        AsService, Launch(MAP_STAND_IN, ready=MAP_READY, prefix="MAPSVC")
    ]
    board: Annotated[AsDevice[SessionBoard], Declare(service="map_service")]
    recorder: AsPresenter[MapRecorder]


def test_a_session_builds_a_device_from_a_box_service(
    build: BuildSession, launchable: None
) -> None:
    """Launch the service, connect the declared device and round-trip a set."""
    app = build(BoxApp)
    detector = app.devices["detector"]
    assert isinstance(detector, Detector)

    async def round_trip() -> None:
        await detector.exposure.set(2.5)
        assert await detector.exposure.get_value() == 2.5

    run_coro(round_trip())


def test_a_device_raises_once_its_service_exits(
    build: BuildSession, launchable: None
) -> None:
    """Raise ServiceExitedError from a read and a write after the service stops."""
    app = build(BoxApp)
    detector = app.devices["detector"]
    assert isinstance(detector, Detector)

    async def round_trip() -> None:
        await detector.exposure.set(2.5)

    run_coro(round_trip())
    app.services["box_service"].stop()

    async def read_and_write() -> None:
        with pytest.raises(ServiceExitedError):
            await asyncio.wait_for(detector.exposure.get_value(), 5)
        with pytest.raises(ServiceExitedError):
            await asyncio.wait_for(detector.exposure.set(1.0), 5)

    run_coro(read_and_write())


def test_a_session_without_sharedbox_loads_neither_sharedbox_nor_fastcs(
    tmp_path: Path,
) -> None:
    """Import neither package while building a session with no services."""
    ran = subprocess.run(
        [sys.executable, "-c", kept_under(tmp_path) + NO_SERVICES],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )

    assert ran.returncode == 0, ran.stderr
    assert ran.stdout.strip().endswith("[]")


def test_a_session_indexes_and_configures_a_map(
    build: BuildSession, launchable: None
) -> None:
    """Index a map, a vector and their device entries, match a mapping protocol, and configure an entry."""
    app = build(MapApp)
    board = app.devices["board"]
    assert isinstance(board, SessionBoard)
    recorder = app.recorder

    assert {"board-detector", "board-detector-region"} <= set(recorder.devices)
    assert "board-detector-gain" not in recorder.devices
    assert {"board-lasers", "board-lasers-1", "board-detector-channels-1"} <= set(
        recorder.devices
    )
    assert str(device_path(board.lasers[1].enable)) == "board / lasers.1.enable"
    assert set(recorder.detectors) == {"board"}
    assert str(device_path(board.detector["gain"])) == "board / detector.gain"

    async def configure() -> None:
        configuration = DeviceConfiguration("configuration")
        added = await configuration.add("board", board)
        assert "board-detector-gain" in added.readings
        assert await configuration.configure("board-detector-gain", 7) == "board"
        gain = board.detector["gain"]
        assert isinstance(gain, SignalRW)
        assert await gain.get_value() == 7

    run_coro(configure())
