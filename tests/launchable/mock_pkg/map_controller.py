"""A FastCS controller whose parts a device reads through box maps and vectors."""

from __future__ import annotations

import enum

from fastcs.attributes import AttrR, AttrRW, AttrW
from fastcs.controllers import Controller, ControllerVector
from fastcs.datatypes import Bool, Enum, Float, Int
from fastcs.methods import command

from redsun.services.sharedbox import LabelledAttrRW


class Mode(enum.Enum):
    """Choices of the detector's `mode`."""

    IDLE = 0
    RUN = 1


class AxisPart(Controller):
    """One axis: a position a block declares, and steps it does not."""

    def __init__(self) -> None:
        super().__init__()
        self.position = AttrRW(Float(prec=3))
        self.steps = AttrR(Int())


class Axes(Controller):
    """Two axes, by name."""

    def __init__(self) -> None:
        super().__init__()
        self.x = AxisPart()
        self.y = AxisPart()


class Counters(Controller):
    """Read-only counts, all of one type."""

    def __init__(self) -> None:
        super().__init__()
        self.pixel = AttrR(Int(), initial_value=4)
        self.line = AttrR(Int(), initial_value=5)


class Region(Controller):
    """A part below the detector."""

    def __init__(self) -> None:
        super().__init__()
        self.width = AttrRW(Int(), initial_value=8)


class Channel(Controller):
    """One numbered channel of the detector."""

    def __init__(self) -> None:
        super().__init__()
        self.level = AttrR(Int(), initial_value=2)


class Detector(Controller):
    """Settings of mixed kinds and value types, a part below them, and a command."""

    def __init__(self, extra: bool) -> None:
        super().__init__()
        self.resets = 0
        self.gain = LabelledAttrRW(
            Int(min=0, max=10), description="Amplifier gain", label="Gain"
        )
        self.count = AttrR(Int(), initial_value=3)
        self.enable = AttrRW(Bool())
        self.values = AttrR(Float(), initial_value=1.5)
        self.keys = AttrW(Int())
        self.mode = AttrRW(Enum(Mode))
        self.region = Region()
        self.channels = ControllerVector({1: Channel(), 2: Channel()})
        if extra:
            self.extra = AttrR(Int())

    @command()
    async def reset(self) -> None:
        """Count one reset."""
        self.resets += 1


class Actions(Controller):
    """Commands only."""

    def __init__(self) -> None:
        super().__init__()
        self.starts = 0
        self.stops = 0

    @command()
    async def start(self) -> None:
        """Count one start."""
        self.starts += 1

    @command()
    async def stop(self) -> None:
        """Count one stop."""
        self.stops += 1


class Laser(Controller):
    """One numbered laser: a switch a block declares, and a power it does not."""

    def __init__(self) -> None:
        super().__init__()
        self.enable = AttrRW(Bool())
        self.power = AttrR(Float(), initial_value=0.5)


class Spare(Controller):
    """A part the test device does not declare."""

    def __init__(self) -> None:
        super().__init__()
        self.gain = AttrRW(Int())


class MapController(Controller):
    """Every part a box map or vector reads, and one no device declares.

    `extra` adds `detector.extra`, so a device filled from the controller
    without it sees the service changed.
    """

    def __init__(self, extra: bool = False) -> None:
        super().__init__()
        self.exposure = AttrRW(Float())
        self.axes = Axes()
        self.counters = Counters()
        self.detector = Detector(extra)
        self.actions = Actions()
        self.empty = Controller()
        self.spare = Spare()
        lasers = ControllerVector({1: Laser(), 2: Laser()})
        lasers.add_attribute("off_after_run", AttrRW(Bool()))
        lasers.add_attribute("power_limit", AttrR(Float()))
        self.lasers = lasers


class ClashPart(Controller):
    """A part serving a name every device already has."""

    def __init__(self) -> None:
        super().__init__()
        self.set_name = AttrR(Int())


class ClashController(Controller):
    """A controller serving, at the top and in a part, a name every device already has."""

    def __init__(self) -> None:
        super().__init__()
        self.exposure = AttrRW(Float())
        self.set_name = AttrR(Int())
        self.part = ClashPart()
