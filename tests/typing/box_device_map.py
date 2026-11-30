"""An entry of a box map or vector has the type the container is subscripted with.

Never imported or executed; checked by the project's normal mypy invocation.
"""

from __future__ import annotations

from typing import assert_type

from ophyd_async.core import Device, SignalR, SignalRW

from redsun.device.sharedbox import BoxDeviceMap, BoxDeviceVector


class LaserBlock(Device):
    enable: SignalRW[bool]


def entries(
    mixed: BoxDeviceMap[Device],
    counters: BoxDeviceMap[SignalR[int]],
    lasers: BoxDeviceVector[LaserBlock],
) -> None:
    assert_type(mixed["gain"], Device)
    assert_type(counters["pixel"], SignalR[int])
    assert_type(lasers[1], LaserBlock)
