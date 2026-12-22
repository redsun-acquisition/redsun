"""The plugin manifest a bundle registers under the `redsun.plugins` group."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from importlib import import_module
from importlib.metadata import entry_points
from importlib.resources import as_file, files
from typing import TYPE_CHECKING, Annotated, Final, Self, TypeVar

import yaml
from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    Field,
    Strict,
    ValidationError,
    WithJsonSchema,
    field_validator,
    model_validator,
)

from redsun.services import STARTUP_TIMEOUT, STOP_TIMEOUT

from .services._service import ArgValue

if TYPE_CHECKING:
    from collections.abc import Callable
    from importlib.metadata import EntryPoint

    from pydantic_core import ErrorDetails

logger = logging.getLogger("redsun")

ENTRY_POINT_GROUP: Final = "redsun.plugins"
CLASS_PATH: Final = r"[A-Za-z_][\w.]*:[A-Za-z_]\w*"
"""A class written as `module:ClassName`, as a regular expression."""
MANIFEST_VERSIONS: Final = (1,)
"""The manifest format versions this redsun reads."""
OWN_PLUGIN: Final = "redsun"
"""The plugin holding what `redsun` itself ships, short hook names included."""

T = TypeVar("T")


def class_path(value: str) -> str:
    """Refuse text that does not name a class as `module:ClassName`."""
    if not re.fullmatch(CLASS_PATH, value):
        raise ValueError(f"{value!r} is not a class path; expected 'module:ClassName'")
    return value


ClassPath = Annotated[
    str,
    AfterValidator(class_path),
    WithJsonSchema({"type": "string", "pattern": f"^{CLASS_PATH}$"}),
]
"""A class named as `module:ClassName`, imported only when a session uses it."""


def ensure_is_whole_integer(value: T) -> T | int:
    """Turn a float with no fractional part into an `int`.

    `1.0` comes back as `1`. Any other value, `1.5` included, comes back unchanged.
    """
    return int(value) if isinstance(value, float) and value.is_integer() else value


FormatVersion = Annotated[int, BeforeValidator(ensure_is_whole_integer), Strict()]
"""The type of `schema_version`: an `int`, which also accepts `1.0` as `1`.

A string, a boolean or a float with a fractional part, such as `1.5`, is refused.
"""


def entry_mapping(value: object) -> object:
    """Read a class path written alone as the entry holding only that class."""
    return {"class": value} if isinstance(value, str) else value


def import_class(path: str) -> type:
    """Import the class *path* names as `module:ClassName`.

    Raises
    ------
    ImportError
        If the module cannot be imported, or holds no such name.
    TypeError
        If the name is not a class.
    """
    module_name, _, class_name = path.partition(":")
    try:
        imported = getattr(import_module(module_name), class_name)
    except AttributeError as e:
        raise ImportError(str(e)) from e
    if not isinstance(imported, type):
        raise TypeError(f"it names {imported!r}, which is not a class")
    return imported


def message_of(problem: ErrorDetails) -> str:
    """Return what a problem says, without the prefix pydantic puts on a raised error."""
    if problem["type"] == "value_error":
        return str(problem["ctx"]["error"])
    return problem["msg"]


def problem_lines(
    error: ValidationError,
    locate: Callable[[list[str | int]], list[str | int]] | None = None,
) -> list[str]:
    """Say each problem of *error* as `section.key: what`.

    *locate* rewrites a problem's location first, for a model that holds
    something differently from the file it was read from.
    """
    lines = []
    for problem in error.errors():
        loc = list(problem["loc"])
        if locate is not None:
            loc = locate(loc)
        where = ".".join(str(part) for part in loc) or "(top level)"
        lines.append(f"{where}: {message_of(problem)}")
    return lines


class ListedClass(BaseModel, extra="forbid", use_attribute_docstrings=True):
    """A class a manifest lists, written as its class path alone or as a mapping."""

    class_path: ClassPath = Field(alias="class")
    """The class, as `module:ClassName`."""

    description: str | None = None
    """One line about the component, for a tool listing what a plugin offers."""


class ListedView(ListedClass):
    """A view class a manifest lists."""

    title: str | None = Field(default=None, min_length=1)
    """The text the window shows for the view, unless the session gives one."""


class ListedDevice(ListedClass):
    """A device class a manifest lists."""

    suggested_services: dict[str, str] | None = None
    """The ids under `services` of the services the plugin ships for the device.

    Each is given by the constructor keyword its prefix fills.
    """


Listed = Annotated[
    ListedClass,
    BeforeValidator(entry_mapping, json_schema_input_type=ClassPath | ListedClass),
]
"""A manifest entry naming a class, read from either way of writing it."""

ListedViewEntry = Annotated[
    ListedView,
    BeforeValidator(entry_mapping, json_schema_input_type=ClassPath | ListedView),
]
"""A manifest entry naming a view class, read from either way of writing it."""

ListedDeviceEntry = Annotated[
    ListedDevice,
    BeforeValidator(entry_mapping, json_schema_input_type=ClassPath | ListedDevice),
]
"""A manifest entry naming a device class, read from either way of writing it."""


class ServiceEntry(BaseModel, extra="forbid", use_attribute_docstrings=True):
    """How a manifest launches a service; a session file may override any of it."""

    description: str | None = None
    """One line about the service, for a tool listing what a plugin offers."""

    module: str
    """Module run as `python -m <module>`."""

    args: list[str] | dict[str, ArgValue] = []
    """Arguments after the module: a list, or options mapped to their values."""

    ready: str | None = None
    """Line the service prints once it serves."""

    startup_timeout: float = STARTUP_TIMEOUT
    """Seconds the session waits for the readiness line."""

    stop_timeout: float = STOP_TIMEOUT
    """Seconds each stop step waits."""


class PluginManifest(BaseModel, extra="forbid", use_attribute_docstrings=True):
    """What a bundle ships, by group, each entry under the id a session names."""

    name: str | None = None
    """The entry point's name; the manifest is left out if it differs."""

    schema_version: FormatVersion = Field(
        default=1, json_schema_extra={"enum": list(MANIFEST_VERSIONS)}
    )
    """The manifest format the file is written for, one of `MANIFEST_VERSIONS`."""

    devices: dict[str, ListedDeviceEntry] = {}
    """Device classes by id."""

    presenters: dict[str, Listed] = {}
    """Presenter classes by id."""

    views: dict[str, ListedViewEntry] = {}
    """View classes by id."""

    stacks: dict[str, Listed] = {}
    """Stack classes by id."""

    providers: dict[str, Listed] = {}
    """Classes registering shared values, by id."""

    services: dict[str, ServiceEntry] = {}
    """Services by id."""

    hooks: dict[str, Listed] = {}
    """Hook provider classes by the short name a session file gives them."""

    @model_validator(mode="after")
    def suggested_services_listed(self) -> Self:
        """Refuse a device suggesting a service this manifest does not list."""
        for device_id, device in self.devices.items():
            for service_id in (device.suggested_services or {}).values():
                if service_id not in self.services:
                    raise ValueError(
                        f"device {device_id!r} suggests service {service_id!r}, "
                        "which services does not list"
                    )
        return self

    @field_validator("schema_version")
    @classmethod
    def supported_schema_version(cls, value: int) -> int:
        """Refuse a manifest format this redsun does not read."""
        if value not in MANIFEST_VERSIONS:
            known = " or ".join(str(version) for version in MANIFEST_VERSIONS)
            raise ValueError(
                f"this redsun reads {known}, not {value}; "
                f"upgrade redsun or write the manifest for {MANIFEST_VERSIONS[-1]}"
            )
        return value


def discover() -> dict[str, PluginManifest]:
    """Read every installed manifest, by entry point name.

    A manifest that cannot be read, or does not validate, is logged with its
    file and every error, and left out whole.
    """
    manifests: dict[str, PluginManifest] = {}
    for found in survey():
        if found.manifest is None:
            logger.error('Plugin "%s" %s', found.name, found.problem)
        else:
            manifests[found.name] = found.manifest
    return manifests


@dataclass(frozen=True, slots=True)
class Found:
    """One entry point of the `redsun.plugins` group, and what reading it gave."""

    name: str
    """The entry point's name, which a session file gives as `plugin_name`."""

    distribution: str | None
    """The distribution registering the entry point, `None` when it is unknown."""

    version: str | None
    """The version of that distribution."""

    manifest: PluginManifest | None
    """The manifest, `None` when it was skipped."""

    problem: str
    """Why the manifest was skipped, empty when it was not."""

    code: str | None = None
    """The cause of the skip, for a program that acts on it; `None` when it names none."""


def survey() -> list[Found]:
    """Read the manifest of every installed plugin, the skipped ones included.

    A manifest that cannot be read, does not validate, names itself otherwise
    than its entry point or has a `hooks` section is skipped, and the
    `problem` of its entry says which.
    """
    found = []
    for plugin in entry_points(group=ENTRY_POINT_GROUP):
        manifest, problem, code = read_manifest(plugin.name, plugin.value)
        distribution, version = installed_as(plugin)
        found.append(
            Found(
                name=plugin.name,
                distribution=distribution,
                version=version,
                manifest=manifest,
                problem=problem,
                code=code,
            )
        )
    return found


def registered(name: str) -> bool:
    """Return whether an installed distribution registers the plugin *name*, its manifest skipped or not."""
    return any(plugin.name == name for plugin in entry_points(group=ENTRY_POINT_GROUP))


def installed_as(plugin: EntryPoint) -> tuple[str | None, str | None]:
    """Return the name and version of the distribution registering *plugin*.

    Both are `None` when the entry point names no distribution, or when its
    metadata cannot be read: a session still builds with such a plugin.
    """
    if plugin.dist is None:
        return None, None
    try:
        return plugin.dist.name, plugin.dist.version
    except (KeyError, TypeError, OSError):
        return None, None


def read_manifest(
    name: str, value: str
) -> tuple[PluginManifest | None, str, str | None]:
    """Return the manifest the entry point *name* gives as *value*, or why it is skipped.

    The third item is the code of the skip: `schema-version-unsupported` when
    the manifest's `schema_version` is a whole number this redsun does not
    read, `None` otherwise.
    """
    try:
        resource = files(name.replace("-", "_")) / value
        with as_file(resource) as path, open(path) as f:
            manifest = PluginManifest.model_validate(yaml.safe_load(f) or {})
    except (ImportError, OSError, yaml.YAMLError) as e:
        return None, f"manifest {value} could not be read and was skipped: {e}", None
    except ValidationError as e:
        lines = "\n".join(f"  {line}" for line in problem_lines(e))
        # a version that is no whole number fails its type, not the version check
        versioned = any(
            p["loc"] == ("schema_version",) and p["type"] == "value_error"
            for p in e.errors()
        )
        return (
            None,
            f"manifest {path} is invalid and was skipped:\n{lines}",
            "schema-version-unsupported" if versioned else None,
        )
    if manifest.name is not None and manifest.name != name:
        return (
            None,
            f'manifest {path} names itself "{manifest.name}" and was skipped.',
            None,
        )
    if manifest.hooks and name != OWN_PLUGIN:
        return (
            None,
            (
                f"manifest {value} has a hooks section and was skipped: "
                "only redsun ships short hook names. Name the provider by its "
                "class path, module:ClassName, in the session."
            ),
            None,
        )
    return manifest, "", None
