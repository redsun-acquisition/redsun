"""Components whose constructors exercise each rule of describing."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, Literal, NewType

from annotated_types import Gt
from ophyd_async.core import Device
from pydantic import BaseModel, Field

from redsun import DeviceMapping, provides

if TYPE_CHECKING:
    from decimal import Decimal as Unavailable

SENTINEL = object()
"""A default `pydantic` cannot write as JSON."""

Later = NewType("Later", "Offset")
"""A `NewType` whose supertype is a name `pydantic` cannot resolve."""


class Calibration(BaseModel):
    """A value a provider could share."""

    offset: float
    """How far readings are shifted."""


class DescribedPresenter:
    """A presenter asking for one parameter of each kind describing sorts."""

    def __init__(
        self,
        scale: float = 1.0,
        /,
        name: str = "",
        *,
        step: Annotated[
            float,
            Gt(0),
            Field(
                title="Step",
                description="How far one press moves.",
                json_schema_extra={"unit": "um"},
            ),
        ] = 1.0,
        mode: Literal["fast", "fine"] = "fine",
        calibration: Calibration,
        devices: DeviceMapping,
        marker: object = SENTINEL,
        missing: Unavailable,
    ) -> None:
        self.name = name


class PrefixedDevice(Device):
    """A device whose prefix may come from a service."""

    def __init__(self, prefix: str, name: str = "") -> None:
        self.prefix = prefix
        super().__init__(name=name)


class LimitedPresenter:
    """A presenter with a limited key and a model-type key, and nothing else to report."""

    def __init__(
        self,
        name: str,
        *,
        step: Annotated[float, Gt(0)] = 1.0,
        calibration: Calibration,
    ) -> None:
        self.name = name


class LabelledPresenter:
    """A presenter needing a label, and taking a note it may go without."""

    def __init__(self, name: str, *, label: str, note: str | None) -> None:
        self.name = name


class OpenDevice(Device):
    """A device taking any keyword besides its prefix."""

    def __init__(self, prefix: str, name: str = "", **kwargs: Any) -> None:
        self.prefix = prefix
        super().__init__(name=name)


class CalibratedDevice(Device):
    """A device taking a model-type key, which the session never fills for a device."""

    def __init__(self, prefix: str, calibration: Calibration, name: str = "") -> None:
        self.prefix = prefix
        super().__init__(name=name)


class ModelledDevice(Device):
    """A device taking an optional model, and a model whose schema `pydantic` cannot write, given and defaulted."""

    def __init__(
        self,
        prefix: str,
        maybe: Calibration | None,
        later: Later,
        unset: Later = SENTINEL,  # type: ignore[assignment]
        name: str = "",
    ) -> None:
        self.prefix = prefix
        super().__init__(name=name)


class MappedDevice(Device):
    """A device asking for the device map, which the session never gives a device."""

    def __init__(self, prefix: str, devices: DeviceMapping, name: str = "") -> None:
        self.prefix = prefix
        super().__init__(name=name)


class RootProvider:
    """A provider sharing a plain type, which a constructor may then go without."""

    @provides
    def root(self) -> Path:
        """Share the folder a presenter works in."""
        return Path()


class RootedPresenter:
    """A presenter needing a folder, which a provider can share."""

    def __init__(self, name: str, *, root: Path) -> None:
        self.name = name
        self.root = root


class UnreadablePresenter:
    """A presenter whose annotation names an attribute its class lacks."""

    def __init__(self, name: str, *, offset: Calibration.nowhere) -> None:  # type: ignore[name-defined]
        self.name = name


class Offset(float):
    """The supertype `Later` names, which `pydantic` does not look up."""


class NotedPresenter:
    """A presenter that builds, with one parameter unannotated and one whose schema `pydantic` cannot write."""

    def __init__(self, name: str, *, gain, later: Later) -> None:  # type: ignore[no-untyped-def]
        self.name = name


class Presenter:
    """A presenter named like the session file's own presenter entries."""

    def __init__(self, name: str, *, gain: float = 1.0) -> None:
        self.name = name
        self.gain = gain
