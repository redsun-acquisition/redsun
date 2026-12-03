from __future__ import annotations

import asyncio
import enum
import json
import re
import warnings
from typing import TYPE_CHECKING, Any, ClassVar, TypeVar, cast, get_args, get_origin

import numpy as np
from bluesky.protocols import Location, Reading
from ophyd_async.core import (
    NO_ARG_VOID_SIGNATURE,
    CommandBackend,
    Device,
    DeviceConnector,
    DeviceFiller,
    DeviceMap,
    DeviceMock,
    DeviceVector,
    SignalBackend,
    SignalDatatypeT,
    SignalR,
    SignalRW,
    SignalW,
    StrictEnum,
    TriggerableCommand,
    make_datakey,
    merge_gathered_dicts,
    walk_devices,
)
from ophyd_async.core._device_filler import _get_device_dict_child_datatype
from ophyd_async.core._signal_backend import make_metadata
from sharedbox import (
    BoxClosedError,
    RequestError,
    RequestSupersededError,
    SegmentNotFoundError,
    SegmentStatus,
    ServerExitedError,
    segment_status,
)

from redsun.aio import cancel_task
from redsun.log import logger

from .._structural import is_union
from ..services._layout import (
    AttributeDescription,
    ControllerDescription,
    NumberDescription,
    ServiceIndex,
    box_class,
    controller_label,
    field_name,
    index_name,
    stream_name,
    walk,
)
from ..services._transports import SHAREDBOX_TRANSPORT

if TYPE_CHECKING:
    import inspect
    from collections.abc import Callable, Iterator, Mapping
    from collections.abc import Set as AbstractSet

    from event_model import DataKey, Limits
    from ophyd_async.core import Callback, SignalDatatype
    from sharedbox import FieldWatch, RequestFuture, SharedBox

__all__ = [
    "AllServed",
    "BoxCommandBackend",
    "BoxDeviceConnector",
    "BoxDeviceMap",
    "BoxDeviceVector",
    "BoxPutError",
    "BoxSignalBackend",
    "ServiceExitedError",
    "stream_name",
]

_ATTACH_RETRY = 0.1
"""Seconds between attempts to attach a service's index."""

EntryT = TypeVar("EntryT", bound=Device)
"""The type of the entries a `BoxDeviceMap` or a `BoxDeviceVector` holds."""

_DATATYPES: dict[str, type] = {
    "int": int,
    "uint": int,
    "float": float,
    "bool": bool,
    "str": str,
    "waveform": np.ndarray,
}
"""Python type of each datatype kind a description names, enums apart."""

_SIGNALS = {"r": SignalR, "w": SignalW, "rw": SignalRW}

_ERROR_TEXT = re.compile(
    r"[\w:-]+\.\w+: (?P<type>\w+):(?: (?P<message>.*))?", re.DOTALL
)
"""The text `sharedbox` gives a request whose handler raised."""

_LABEL = re.compile(r"[\w:-]+\.\w+: ")
"""The box class and field `sharedbox` puts in front of the text of a failed request."""


class AllServed(Device):
    """A device that takes everything its service serves below it.

    A `BoxDeviceConnector` fills it with every attribute, command and
    child of its part of the service, and its children the same way, even
    when the device above it connects with `declared_only=True`.

    Deprecated, and removed in 0.19.0: declare a `BoxDeviceMap[Device]` and
    read its entries by key.

    ```python
    class Flyer(Device):
        exposure: SignalRW[float]
        detector: AllServed
    ```

    Warns
    -----
    DeprecationWarning
        Whenever one is created.
    """

    def __init__(
        self, name: str = "", connector: DeviceConnector | None = None
    ) -> None:
        warnings.warn(
            "AllServed is deprecated and will be removed in 0.19.0: declare a "
            "BoxDeviceMap[Device] and read its entries by key",
            DeprecationWarning,
            stacklevel=2,
        )
        super().__init__(name=name, connector=connector)


def _readable_below(device: Device) -> list[SignalR[Any]]:
    """Return every signal below `device` that can be read, at any depth."""
    return [d for d in walk_devices(device).values() if isinstance(d, SignalR)]


async def _configuration_readings(device: Device) -> dict[str, Reading[Any]]:
    """Return the readings of every readable signal below `device`."""
    return await merge_gathered_dicts([s.read() for s in _readable_below(device)])


async def _configuration_keys(device: Device) -> dict[str, DataKey]:
    """Return the data keys of every readable signal below `device`."""
    return await merge_gathered_dicts([s.describe() for s in _readable_below(device)])


def _expose_entry_type(cls: Any, box: type, plain: Any) -> None:
    """Add `plain[T]` to the bases of `cls` when it subclasses `box[T]` directly.

    `ophyd-async` finds a container's entry type only on a direct
    `DeviceMap[T]` or `DeviceVector[T]` base, so it would refuse a subclass of
    `BoxDeviceVector[T]` when the subclass's parent is built.
    """
    # shortcut: drop this once ophyd-async looks for the entry type on any base
    # whose origin subclasses DeviceMap or DeviceVector
    for base in cls.__dict__.get("__orig_bases__", ()):
        if get_origin(base) is box:
            cls.__orig_bases__ = (*cls.__orig_bases__, plain[get_args(base)[0]])
            return


class BoxDeviceMap(DeviceMap[EntryT]):
    """A part of a service, read by name, which `BoxDeviceConnector` fills.

    The connector fills it when it connects, keyed by each name the service
    serves in that part; its entries are never attributes. Connecting again
    with `force_reconnect=True` keeps the same entries and points them at the
    boxes the service serves then, so an entry taken earlier keeps working.
    `EntryT` is `Device` for entries of any kind, or the one type every entry
    has. Declared with `Format.CHILD`, it adds every readable signal below it
    to its parent's `read_configuration()`.

    ```python
    class MyStage(StandardReadable):
        detector: Annotated[BoxDeviceMap[Device], Format.CHILD]


    stage.detector["gain"]
    ```
    """

    # an __eq__ of its own sets __hash__ to None, so it is put back
    __hash__ = DeviceMap.__hash__

    def __init_subclass__(cls, **kwargs: Any) -> None:
        """Let `ophyd-async` find the entry type of a subclass."""
        super().__init_subclass__(**kwargs)
        _expose_entry_type(cls, BoxDeviceMap, DeviceMap)

    def __eq__(self, other: object) -> bool:
        """Compare by identity, as two maps with the same entries are still two."""
        return self is other

    async def read_configuration(self) -> dict[str, Reading[Any]]:
        """Return the readings of every readable signal below the map."""
        return await _configuration_readings(self)

    async def describe_configuration(self) -> dict[str, DataKey]:
        """Return the data keys of every readable signal below the map."""
        return await _configuration_keys(self)


class BoxDeviceVector(DeviceVector[EntryT]):
    """A part of a service, read by number, which `BoxDeviceConnector` fills.

    The connector fills it when it connects, keyed by the number of each part
    the service serves under it; its entries are never attributes. Connecting
    again with `force_reconnect=True` keeps the same entries and points them
    at the boxes the service serves then, so an entry taken earlier keeps
    working. A subclass may declare members of the vector itself, which are
    read by attribute.
    Declared with `Format.CHILD`, it adds every readable signal below it,
    its own members included, to its parent's `read_configuration()`.

    ```python
    class Lasers(BoxDeviceVector[LaserBlock]):
        off_after_run: SignalRW[bool]


    stage.lasers[1].enable
    ```
    """

    # an __eq__ of its own sets __hash__ to None, so it is put back
    __hash__ = DeviceVector.__hash__

    def __init_subclass__(cls, **kwargs: Any) -> None:
        """Let `ophyd-async` find the entry type of a subclass such as `Lasers`."""
        super().__init_subclass__(**kwargs)
        _expose_entry_type(cls, BoxDeviceVector, DeviceVector)

    def __eq__(self, other: object) -> bool:
        """Compare by identity, as two vectors with the same entries are still two."""
        return self is other

    async def read_configuration(self) -> dict[str, Reading[Any]]:
        """Return the readings of every readable signal below the vector."""
        return await _configuration_readings(self)

    async def describe_configuration(self) -> dict[str, DataKey]:
        """Return the data keys of every readable signal below the vector."""
        return await _configuration_keys(self)


class BoxPutError(Exception):
    """A service refused a write or a command, or it raised while running it."""

    attribute: str
    """Name of the attribute or command the service refused."""

    def __init__(self, attribute: str, message: str) -> None:
        super().__init__(f"{attribute}: {message}")
        self.attribute = attribute


class ServiceExitedError(ConnectionError):
    """The service that created a box has stopped, so its values are no longer current."""

    def __init__(self, box: str) -> None:
        super().__init__(f"the service that created {box!r} has exited")


def _first_difference(
    old: ControllerDescription, new: ControllerDescription, path: str = "root"
) -> str | None:
    """Return the path of the first attribute, command or child that differs, or None."""
    for name in sorted({*old["attributes"], *new["attributes"]}):
        before = old["attributes"].get(name)
        after = new["attributes"].get(name)
        if (before and before["access"], before and before["datatype"]) != (
            after and after["access"],
            after and after["datatype"],
        ):
            return f"{path}/{name}"
    for name in sorted({*old["commands"], *new["commands"]}):
        if (name in old["commands"]) != (name in new["commands"]):
            return f"{path}/{name}"
    for key in sorted({*old["children"], *new["children"]}):
        if key not in old["children"] or key not in new["children"]:
            return f"{path}/{key}"
        if difference := _first_difference(
            old["children"][key], new["children"][key], f"{path}/{key}"
        ):
            return difference
    return None


def _box_key(description: ControllerDescription) -> str:
    """Return the key of the box of `description`, the same across runs of a service."""
    return ":".join(description["path"])


def _filled(
    device: Device, description: ControllerDescription, declared_only: bool
) -> Iterator[ControllerDescription]:
    """Yield `description` and the controllers below it that `device` fills, parents first."""
    if not declared_only or isinstance(
        device, (DeviceVector, AllServed, BoxDeviceMap, BoxDeviceVector)
    ):
        # shortcut: a vector's entries are made by the fill, after the boxes are
        # attached, so everything below it is attached; filter by the entry type
        # if a vector entry ever leaves out a sub-controller with a box
        yield from walk(description)
        return
    yield description
    declared = dict(device.children())
    for key, child in description["children"].items():
        if key in declared:
            yield from _filled(declared[key], child, declared_only)


def _declared_names(device: Device) -> set[str]:
    """Return the served names the children of `device` stand for.

    A child declared with a trailing underscore, such as `name_`, stands for
    the name without it, which is how `ophyd-async`'s filler matches them.
    """
    return {name.rstrip("_") for name, _ in device.children()}


def _entry_annotation(container: Device) -> Any:
    """Return the type argument `container` was subscripted with, as written."""
    if (subscripted := getattr(container, "__orig_class__", None)) is not None:
        return next(iter(get_args(subscripted)), None)
    for base in getattr(type(container), "__orig_bases__", ()):
        if args := get_args(base):
            return args[0]
    return None


def _held(container: Device) -> Any:
    """Return the entry type `container` holds, or `Device` when it names none."""
    held = _get_device_dict_child_datatype(container)
    if isinstance(held, type) or get_origin(held) is not None:
        return held
    return Device


def _is_signal_kind(held: Any) -> bool:
    """Tell whether `held` is a kind of signal or command, which holds no part."""
    origin = get_origin(held) or held
    return isinstance(origin, type) and issubclass(
        origin, (SignalR, SignalW, TriggerableCommand)
    )


def _kind_text(kind: Any) -> str:
    """Return `kind` as code writes it, such as `SignalR[int]`."""
    origin = get_origin(kind) or kind
    name = getattr(origin, "__name__", str(origin))
    if args := get_args(kind):
        return f"{name}[{', '.join(getattr(a, '__name__', str(a)) for a in args)}]"
    return name


def _value_type(held: Any) -> Any:
    """Return the value type of a signal kind such as `SignalR[int]`, or `None`."""
    args = get_args(held)
    return args[0] if args and _is_signal_kind(held) else None


def _check_entry(device: Device, name: str, kind: type[Device], held: Any) -> None:
    """Refuse an entry `name` served as a `kind` that the entry type `held` is not.

    Raises
    ------
    TypeError
        `held` is not `Device`, and `kind` is not its kind.
    """
    if held is Device:
        return
    if (get_origin(held) or held) is not kind:
        raise TypeError(
            f"{device.name}: the service serves {name!r} as a {kind.__name__}, "
            f"and this map holds {_kind_text(held)}"
        )


def _check_clash(
    device: Device,
    name: str,
    existing: AbstractSet[str],
    description: ControllerDescription,
) -> None:
    """Refuse a served `name` that would shadow an attribute `device` already has.

    The test is the one `ophyd-async`'s filler makes, an attribute that is
    there and truthy, so a falsy one still reaches the filler, which renames
    a reserved name with a trailing underscore.

    Raises
    ------
    TypeError
        `name` is not one of `existing` and `device` has a truthy attribute so named.
    """
    if name not in existing and getattr(device, name, None):
        raise TypeError(
            f"{controller_label(description)}: the service serves {name!r}, which "
            f"would shadow {type(device).__name__}.{name}; rename it in the "
            "service, or read this part through a BoxDeviceMap"
        )


def _attached_name(boxes: Mapping[str, SharedBox], key: str) -> str:
    """Return the name of the box attached under `key`, or `key` before it is attached."""
    box = boxes.get(key)
    return key if box is None else box.name


def _check_alive(box: SharedBox) -> None:
    """Raise `ServiceExitedError` when the service that created `box` has stopped.

    The service has stopped when its process ended or, on Linux, when it removed the
    box. A closed box is left to raise `BoxClosedError` on use.
    """
    if not box.closed and segment_status(box.name) is not SegmentStatus.RUNNING:
        raise ServiceExitedError(box.name)


def _limits(datatype: NumberDescription) -> Limits:
    """Return the control and alarm ranges the service gives, each when it sets an end."""
    limits: Limits = {}
    if "min" in datatype or "max" in datatype:
        limits["control"] = {"low": datatype.get("min"), "high": datatype.get("max")}
    if "min_alarm" in datatype or "max_alarm" in datatype:
        limits["alarm"] = {
            "low": datatype.get("min_alarm"),
            "high": datatype.get("max_alarm"),
        }
    return limits


def _service_message(error: RequestError, box: SharedBox) -> str:
    """Return the message the service's handler raised, or its exception type when empty.

    A request that failed for another reason, such as a stopping service, gives its
    text without the box class and field.

    Raises
    ------
    ServiceExitedError
        The request failed for another reason and the service has stopped.
    """
    text = str(error)
    if match := _ERROR_TEXT.fullmatch(text):
        return match["message"] or match["type"]
    _check_alive(box)
    return _LABEL.sub("", text, count=1)


async def _answered(box: SharedBox, attribute: str, request: RequestFuture[Any]) -> Any:
    """Wait for the answer to `request` and return what the service's handler returned.

    Raises
    ------
    BoxPutError
        The service's handler raised, or another writer's request replaced this one.
    ServiceExitedError
        The service ended before it answered.
    """
    try:
        return await request
    except RequestSupersededError:
        raise BoxPutError(attribute, "superseded by another writer") from None
    except ServerExitedError:
        raise ServiceExitedError(box.name) from None
    except RequestError as error:
        raise BoxPutError(attribute, _service_message(error, box)) from None


class BoxSignalBackend(SignalBackend[SignalDatatypeT]):
    """A signal backed by one attribute of a controller box."""

    def __init__(self, datatype: type[SignalDatatypeT] | None) -> None:
        super().__init__(datatype)
        self._boxes: Mapping[str, SharedBox] = {}
        self._box_key = ""
        self._attribute = ""
        self._description: AttributeDescription
        self._names: list[str] = []
        self._enum: type[enum.Enum]
        self._field = ""
        self._lock = asyncio.Lock()
        self._callback: Callback[Reading[SignalDatatypeT]] | None = None
        self._follower: asyncio.Task[None] | None = None

    def _bind(
        self,
        boxes: Mapping[str, SharedBox],
        box_key: str,
        attribute: str,
        description: AttributeDescription,
    ) -> None:
        """Say which attribute of which box this backend reads and writes."""
        self._boxes = boxes
        self._box_key = box_key
        self._attribute = attribute
        self._description = description
        datatype = description["datatype"]
        self._names = datatype["names"] if datatype["kind"] == "enum" else []
        self._field = field_name(attribute)

    def _box_name(self) -> str:
        """Return the name of the attached box, the key before it is attached."""
        return _attached_name(self._boxes, self._box_key)

    def _box(self) -> SharedBox:
        """Return the attached box of the attribute."""
        return self._boxes[self._box_key]

    def _box_field(self) -> Any:
        """Return the `Attr` or `Setting` of the attribute in the attached box."""
        return getattr(self._box(), self._field)

    def source(self, name: str, read: bool) -> str:
        """Return the location of the attribute."""
        return f"sharedbox://{self._box_name()}/{self._attribute}"

    async def connect(self, timeout: float) -> None:
        """Check the declared datatype against the description.

        Raises
        ------
        TypeError
            The declared datatype is not what the service serves.
        """
        self._check_datatype(self._description["datatype"]["kind"])
        if self._callback:
            self._follow_readback(self._callback)

    def _check_datatype(self, kind: str) -> None:
        """Take the served datatype, or check the declared one against it.

        Raises
        ------
        TypeError
            The declared datatype is not what the service serves.
        """
        if kind == "enum":
            if self.datatype is None:
                self.datatype = StrictEnum(  # type: ignore[call-arg, assignment]
                    self._attribute, {name.upper(): name for name in self._names}
                )
            declared = self.datatype
            if (
                isinstance(declared, type)
                and issubclass(declared, enum.Enum)
                and {member.value for member in declared} == set(self._names)
            ):
                self._enum = declared
                return
            served = f"enum of {self._names}"
        else:
            expected = _DATATYPES[kind]
            if self.datatype is None:
                self.datatype = expected
                return
            if (get_origin(self.datatype) or self.datatype) is expected:
                return
            served = expected.__name__
        raise TypeError(
            f"{self._box_name()}: {self._attribute} is declared as {self.datatype} "
            f"but the service serves {served}"
        )

    def _decode(self, raw: Any) -> SignalDatatypeT:
        """Return the value `raw`, as a box holds it, as the signal's datatype."""
        value = raw
        match self._description["datatype"]["kind"]:
            case "uint":
                value = int(raw)
            case "enum":
                value = self._enum(self._names[raw])
        # sharedbox builds the box class at runtime, so no checker sees the
        # field's type; connect checked it against the signal's datatype
        return cast("SignalDatatypeT", value)

    def _encode(self, value: Any) -> object:
        """Return `value` as the box field holds it.

        Raises
        ------
        ValueError
            A string or a waveform is larger than the field holds, or an enum name is
            not one the field has.
        """
        datatype = self._description["datatype"]
        match datatype["kind"]:
            case "uint":
                return np.uint64(value)
            case "enum":
                name = str(value.value if isinstance(value, enum.Enum) else value)
                if name not in self._names:
                    raise ValueError(
                        f"{self._attribute}: {name!r} is not one of {self._names}"
                    )
                return self._names.index(name)
            case "waveform":
                array = np.asarray(value, dtype=datatype["dtype"])
                shape = datatype["shape"]
                if array.ndim != len(shape) or any(
                    size > limit for size, limit in zip(array.shape, shape, strict=True)
                ):
                    raise ValueError(
                        f"{self._attribute}: a waveform of shape {array.shape} does "
                        f"not fit the field's {tuple(shape)}"
                    )
                return array
            case "str":
                size = len(str(value).encode())
                if size > datatype["capacity"]:
                    raise ValueError(
                        f"{self._attribute}: a string of {size} bytes does not fit "
                        f"the field's {datatype['capacity']}"
                    )
        return value

    def _reading(self) -> Reading[SignalDatatypeT]:
        """Return the value the service last published as a reading."""
        stored = self._box_field().read()
        return Reading(
            value=self._decode(stored["value"]),
            timestamp=stored["timestamp_ns"] / 1e9,
            alarm_severity=0,
        )

    def _current(self) -> Reading[SignalDatatypeT]:
        """Return the reading, refusing it once the service has stopped."""
        _check_alive(self._box())
        return self._reading()

    async def put(self, value: SignalDatatypeT | None) -> None:
        """Write `value` and wait until the service has put it.

        Raises
        ------
        TypeError
            `value` is None.
        ValueError
            A string or a waveform is larger than the field holds, or an enum name is
            not one the field has.
        BoxPutError
            The service refused the value or its put raised.
        ServiceExitedError
            The service that created the box has ended.
        """
        if value is None:
            raise TypeError(f"{self._attribute}: a put to a box needs a value")
        async with self._lock:
            _check_alive(self._box())
            await _answered(
                self._box(), self._attribute, self._box_field().set(self._encode(value))
            )

    async def get_datakey(self, source: str) -> DataKey:
        """Return the data key, with the units, precision, limits and choices served.

        A description and a label the service served for the attribute are
        added as `description` and `label`; an attribute served without one
        gets no such key.
        """
        datatype = self._description["datatype"]
        # TODO: ask ophyd-async to export make_metadata from ophyd_async.core
        match datatype["kind"]:
            case "int" | "uint" | "float":
                metadata = make_metadata(
                    self.datatype, datatype.get("units"), datatype.get("precision")
                )
                if limits := _limits(datatype):
                    metadata["limits"] = limits
            case _:
                metadata = make_metadata(self.datatype)
        datakey = make_datakey(
            self.datatype,  # type: ignore[arg-type]
            self._current()["value"],
            source,
            metadata,
        )
        if text := self._description["description"]:
            # event-model's DataKey takes keys beyond those its TypedDict names
            datakey["description"] = text  # type: ignore[typeddict-unknown-key]
        # the index of a service running an older redsun has no label
        if label := self._description.get("label"):
            datakey["label"] = label  # type: ignore[typeddict-unknown-key]
        return datakey

    async def get_reading(self) -> Reading[SignalDatatypeT]:
        """Return the current value."""
        return self._current()

    async def get_value(self) -> SignalDatatypeT:
        """Return the current value."""
        return self._current()["value"]

    async def get_location(self) -> Location[SignalDatatypeT]:
        """Return the last value written and the value the service published.

        A read-only attribute has no setpoint, so its setpoint is its value.
        """
        _check_alive(self._box())
        stored = self._box_field().read()
        readback = self._decode(stored["value"])
        setpoint = (
            self._decode(stored["setpoint"])
            if "w" in self._description["access"]
            else readback
        )
        return Location(setpoint=setpoint, readback=readback)

    def set_callback(self, callback: Callback[Reading[SignalDatatypeT]] | None) -> None:
        """Call `callback` with the current reading, then with each new one."""
        if callback and self._callback:
            raise RuntimeError("Cannot set a callback when one is already set")
        if callback:
            self._follow_readback(callback)
            self._callback = callback
            return
        self._callback = None
        if self._follower is not None:
            # ophyd-async unsubscribes on the caller's thread, often the GUI's
            cancel_task(self._follower)
            self._follower = None

    def _follow_readback(self, callback: Callback[Reading[SignalDatatypeT]]) -> None:
        """Call `callback` with the current reading, then follow the box's value."""
        if self._follower is not None:
            cancel_task(self._follower)
        watch = self._box().watch(self._field)
        reading = self._reading()
        callback(reading)
        self._follower = asyncio.create_task(
            self._follow(watch, callback, reading["timestamp"])
        )

    async def _follow(
        self,
        watch: FieldWatch[object],
        callback: Callback[Reading[SignalDatatypeT]],
        delivered: float,
    ) -> None:
        """Call `callback` with the reading after each write to the value.

        A wake that leaves the timestamp as it was, such as a write to the setpoint
        only, delivers nothing.
        """
        try:
            async for _ in watch:
                try:
                    reading = self._reading()
                    if reading["timestamp"] == delivered:
                        continue
                    delivered = reading["timestamp"]
                    callback(reading)
                except BoxClosedError:
                    return
                except Exception:  # noqa: BLE001
                    logger.exception(
                        "callback of %s/%s failed", self._box_name(), self._attribute
                    )
        except BoxClosedError:
            return


class BoxCommandBackend(CommandBackend[[], None]):
    """A command backed by one field of a controller box."""

    def __init__(self) -> None:
        super().__init__(NO_ARG_VOID_SIGNATURE)
        self._boxes: Mapping[str, SharedBox] = {}
        self._box_key = ""
        self._command = ""
        self._field = ""
        self._lock = asyncio.Lock()

    def _bind(self, boxes: Mapping[str, SharedBox], box_key: str, command: str) -> None:
        """Say which command of which box this backend runs."""
        self._boxes = boxes
        self._box_key = box_key
        self._command = command
        self._field = field_name(command)

    def source(self, name: str) -> str:
        """Return the location of the command."""
        return (
            f"sharedbox://{_attached_name(self._boxes, self._box_key)}/{self._command}"
        )

    async def connect(self, timeout: float) -> None:
        """Do nothing: the box is attached with the device."""

    async def execute(self) -> None:
        """Run the command and wait until the service has finished it.

        Raises
        ------
        BoxPutError
            The command raised in the service.
        ServiceExitedError
            The service that created the box has ended.
        """
        box = self._boxes[self._box_key]
        async with self._lock:
            _check_alive(box)
            await _answered(box, self._command, getattr(box, self._field)())


def _command_backend(signature: inspect.Signature | None) -> BoxCommandBackend:
    """Return a command backend, refusing a command with arguments or a result."""
    if signature is not None:
        raise TypeError(
            "the sharedbox transport carries only commands without arguments "
            f"or a result; got {signature}"
        )
    return BoxCommandBackend()


class BoxDeviceConnector(DeviceConnector):
    """Connect a device to the boxes of a service.

    The top device attaches the index and the boxes of the service and fills
    itself and its children from what the index describes. A child gets its
    part of the description from its parent.

    A declared `DeviceMap` takes one signal per attribute of its part of the
    service, keyed by the attribute's name; an attribute whose signal type
    the map does not hold fails `connect`, naming it. A declared
    [`BoxDeviceMap`][redsun.device.sharedbox.BoxDeviceMap] or
    [`BoxDeviceVector`][redsun.device.sharedbox.BoxDeviceVector] takes every
    entry of its part that its entry type allows. A map in mock mode stays
    empty.

    Parameters
    ----------
    declared_only
        Fill only the signals, commands and children the device declares,
        and skip the rest of what the service serves. Declared children
        follow the same rule, except that a declared `DeviceVector`,
        `BoxDeviceMap` or `BoxDeviceVector` takes every entry the service
        serves, and a declared
        [`AllServed`][redsun.device.sharedbox.AllServed] takes everything
        served below it.
    """

    mock_device_vector_children: ClassVar[list[int]] = [1, 2]

    def __init__(self, prefix: str = "", *, declared_only: bool = False) -> None:
        self._prefix = prefix
        self._declared_only = declared_only
        self._description: ControllerDescription | None = None
        self._boxes: dict[str, SharedBox] = {}
        self._is_child = False
        self._is_filled = False

    def create_children_from_annotations(self, device: Device) -> None:
        """Create the signals, commands and children the device declares.

        Raises
        ------
        TypeError
            A declared `BoxDeviceMap` or `BoxDeviceVector` has a union entry
            type.
        """
        if hasattr(self, "_filler"):
            return
        self._filler: DeviceFiller[
            BoxSignalBackend[SignalDatatype], BoxDeviceConnector, BoxCommandBackend
        ] = DeviceFiller(
            device=device,
            signal_backend_factory=BoxSignalBackend,
            device_connector_factory=BoxDeviceConnector,
            command_backend_factory=_command_backend,
        )
        for create in (
            self._filler.create_signals_from_annotations,
            self._filler.create_commands_from_annotations,
            self._filler.create_devices_from_annotations,
        ):
            list(create(filled=False))
        self._filler.check_created()
        for name, child in device.children():
            if isinstance(child, (BoxDeviceMap, BoxDeviceVector)) and is_union(
                _entry_annotation(child)
            ):
                box = (
                    "BoxDeviceMap"
                    if isinstance(child, BoxDeviceMap)
                    else "BoxDeviceVector"
                )
                raise TypeError(
                    f"{type(device).__name__}.{name}: a {box} takes one entry "
                    "type, or Device for any"
                )

    async def connect_mock(self, device: Device, mock: DeviceMock[Device]) -> None:
        """Connect with mock backends, needing no service."""
        if isinstance(device, DeviceVector):
            self._filler.create_device_dict_entries_to_mock(
                self.mock_device_vector_children
            )
        device.set_name(device.name)
        await super().connect_mock(device, mock)

    async def connect_real(
        self, device: Device, timeout: float, force_reconnect: bool
    ) -> None:
        """Attach the boxes of the service, fill the device from them and connect it."""
        if not self._is_child and (self._description is None or force_reconnect):
            await self._attach(device, timeout)
        description = self._description
        assert description is not None
        if not self._is_filled:
            self._fill(device, description)
            self._is_filled = True
        where = description["box"] or controller_label(description)
        names = sorted(
            [
                *description["attributes"],
                *description["commands"],
                *description["children"],
            ]
        )
        self._filler.check_filled(f"{where}: {names}")
        device.set_name(device.name)
        await super().connect_real(device, timeout, force_reconnect)

    async def _attach(self, device: Device, timeout: float) -> None:
        """Attach the index, retrying until `timeout`, then every box it names."""
        description = await self._read_index(timeout)
        if (
            self._is_filled
            and self._description is not None
            and (difference := _first_difference(self._description, description))
        ):
            raise RuntimeError(
                f"{difference} differs from what the device was filled from; "
                f"the device must be built again"
            )
        self._swap_boxes(self._attach_boxes(device, description))
        self._description = description
        SHAREDBOX_TRANSPORT.hold(self)

    def close(self) -> None:
        """Close the boxes this device attached.

        The session closes them when it shuts down, after which a read, a
        write or a command on the device raises `sharedbox.BoxClosedError`.
        Connecting the device again with `force_reconnect=True` attaches them
        anew.
        """
        for box in self._boxes.values():
            box.close()

    async def _read_index(self, timeout: float) -> ControllerDescription:
        """Return the description the index box holds, retrying until `timeout`.

        Raises
        ------
        TimeoutError
            If no service publishes the index within `timeout`.
        """
        name = index_name(self._prefix)
        try:
            async with asyncio.timeout(timeout):
                while True:
                    try:
                        index = ServiceIndex.attach(name)
                        break
                    except SegmentNotFoundError:
                        await asyncio.sleep(_ATTACH_RETRY)
        except TimeoutError:
            raise TimeoutError(f"no sharedbox service publishes {name!r}") from None
        try:
            description: ControllerDescription = json.loads(index.description)
        finally:
            index.close()
        return description

    def _attach_boxes(
        self, device: Device, description: ControllerDescription
    ) -> dict[str, SharedBox]:
        """Attach the box of every controller in `description` the device fills, by key.

        The boxes attached so far are closed if one cannot be.
        """
        attached: dict[str, SharedBox] = {}
        try:
            for node in _filled(device, description, self._declared_only):
                if node["box"] is not None:
                    attached[_box_key(node)] = box_class(node).attach(node["box"])
        except BaseException:
            for box in attached.values():
                box.close()
            raise
        return attached

    def _swap_boxes(self, attached: Mapping[str, SharedBox]) -> None:
        """Put `attached` in place of the boxes held, closing those."""
        old = list(self._boxes.values())
        self._boxes.clear()
        self._boxes.update(attached)
        for box in old:
            box.close()

    def _fill(self, device: Device, description: ControllerDescription) -> None:
        """Create the signals, commands and children `description` names."""
        if isinstance(device, BoxDeviceMap):
            self._fill_box_map(device, description)
            return
        if isinstance(device, BoxDeviceVector):
            self._fill_box_vector(device, description)
            return
        if isinstance(device, DeviceMap):
            self._fill_map(device, description)
            return
        declared_only = self._declared_only and not isinstance(device, AllServed)
        existing = _declared_names(device)
        declared = (
            existing if declared_only and not isinstance(device, DeviceVector) else None
        )

        def wanted(name: str) -> bool:
            return declared is None or name in declared

        self._fill_members(device, description, wanted, existing)
        for key, child in description["children"].items():
            if wanted(key):
                _check_clash(device, key, existing, description)
                self._fill_child(device, key, child, declared_only)

    def _fill_members(
        self,
        device: Device,
        description: ControllerDescription,
        wanted: Callable[[str], bool],
        existing: AbstractSet[str],
    ) -> None:
        """Create, as attributes, the signals and commands `description` names that `wanted` keeps.

        `existing` names the children `device` had before it was filled, which
        a served name fills rather than shadows.

        Raises
        ------
        TypeError
            A served name would shadow another attribute of `device`.
        """
        box = description["box"]
        for name, attribute in description["attributes"].items():
            if wanted(name):
                assert box is not None
                _check_clash(device, name, existing, description)
                backend = self._filler.fill_child_signal(
                    name, _SIGNALS[attribute["access"]]
                )
                backend._bind(self._boxes, _box_key(description), name, attribute)
        for name in description["commands"]:
            if wanted(name):
                assert box is not None
                _check_clash(device, name, existing, description)
                self._filler.fill_child_command(name, TriggerableCommand)._bind(
                    self._boxes, _box_key(description), name
                )

    def _fill_box_map(
        self, device: BoxDeviceMap[Any], description: ControllerDescription
    ) -> None:
        """Fill `device` with one entry per part of `description`, keyed by its served name.

        Raises
        ------
        TypeError
            The service serves an entry the map's entry type does not allow.
        """
        held = _held(device)
        key = _box_key(description)
        for name, attribute in description["attributes"].items():
            kind = _SIGNALS[attribute["access"]]
            _check_entry(device, name, kind, held)
            backend: BoxSignalBackend[Any] = BoxSignalBackend(_value_type(held))
            device[name] = kind(backend)
            backend._bind(self._boxes, key, name, attribute)
        for name in description["commands"]:
            _check_entry(device, name, TriggerableCommand, held)
            command = _command_backend(None)
            device[name] = TriggerableCommand(command)
            command._bind(self._boxes, key, name)
        for name, child in description["children"].items():
            if _is_signal_kind(held):
                raise TypeError(
                    f"{device.name}: the service serves the part {name!r}, and "
                    f"this map holds {_kind_text(held)}"
                )
            device[name] = self._map_entry(held, child)

    def _fill_box_vector(
        self, device: BoxDeviceVector[Any], description: ControllerDescription
    ) -> None:
        """Fill the members `device` declares, and its entries by the number of each part.

        The vector's own attributes and commands are filled as any device's
        are: an undeclared one only without `declared_only`.

        Raises
        ------
        TypeError
            A part below the vector is not numbered.
        """
        declared = _declared_names(device)
        self._fill_members(
            device,
            description,
            lambda name: not self._declared_only or name in declared,
            declared,
        )
        held = _held(device)
        for key, child in description["children"].items():
            if not key.isdigit():
                raise TypeError(
                    f"{controller_label(description)}: the service serves the part "
                    f"{key!r} below a BoxDeviceVector, which holds numbered parts only"
                )
            device[int(key)] = self._map_entry(held, child)

    def _map_entry(self, held: Any, child: ControllerDescription) -> Device:
        """Return the entry a box map or vector holding `held` makes of the part `child`.

        A map of any entries makes a `BoxDeviceMap[Device]`, or a
        `BoxDeviceVector` of them when the part's own parts are all numbered;
        any other holds a `held`, filled from `child` on connect.
        """
        connector = BoxDeviceConnector()
        entry: Device
        if held is Device:
            numbered = bool(child["children"]) and all(
                part.isdigit() for part in child["children"]
            )
            entry = (
                BoxDeviceVector[BoxDeviceMap[Device]](connector=connector)
                if numbered
                else BoxDeviceMap[Device](connector=connector)
            )
        else:
            entry = held(connector=connector)
        connector._description = child
        connector._boxes = self._boxes
        connector._is_child = True
        connector._declared_only = self._declared_only
        return entry

    def _fill_map(
        self, device: DeviceMap[Any], description: ControllerDescription
    ) -> None:
        """Create one entry of `device` per attribute `description` names.

        Raises
        ------
        TypeError
            An attribute's signal type is not the one the map holds.
        """
        held = get_args(_get_device_dict_child_datatype(device))
        for name, attribute in description["attributes"].items():
            signal_type: type[Any] = _SIGNALS[attribute["access"]]
            if held:
                signal_type = signal_type[held[0]]
            backend = self._filler.fill_child_signal(name, signal_type, map_key=name)
            backend._bind(self._boxes, _box_key(description), name, attribute)

    def _fill_child(
        self,
        device: Device,
        key: str,
        child: ControllerDescription,
        declared_only: bool,
    ) -> None:
        """Create the child device `key` of `device`, filled from `child` on connect."""
        if isinstance(device, DeviceVector):
            connector = self._filler.fill_child_device(
                device.name, Device, map_key=int(key)
            )
        else:
            vector = bool(child["children"]) and all(
                part.isdigit() for part in child["children"]
            )
            connector = self._filler.fill_child_device(
                key, DeviceVector if vector else Device
            )
        connector._description = child
        connector._boxes = self._boxes
        connector._is_child = True
        connector._declared_only = declared_only
