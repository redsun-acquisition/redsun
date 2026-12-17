"""A class named and keyed like one in `described`, which also takes any keyword."""

from __future__ import annotations

from typing import Any

from ophyd_async.core import Device


class PrefixedDevice(Device):
    """A device named like `described.PrefixedDevice`, taking any keyword besides its prefix."""

    def __init__(self, prefix: str, name: str = "", **kwargs: Any) -> None:
        self.prefix = prefix
        super().__init__(name=name)
