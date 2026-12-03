from __future__ import annotations

import asyncio
import inspect
import logging
import multiprocessing
import sys
import threading
import weakref
from collections import Counter
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, nullcontext
from copy import deepcopy
from dataclasses import replace
from enum import StrEnum
from functools import partial
from itertools import chain, combinations
from pathlib import Path
from typing import (
    TYPE_CHECKING,
    Any,
    ClassVar,
    Final,
    Literal,
    Self,
    TypeAlias,
    TypeVar,
    cast,
    overload,
)

import yaml
from event_model import DocumentRouter

from redsun.aio import clear_async_backend, run_coro, set_async_backend
from redsun.catalog import CatalogAddress
from redsun.compute import ComputeSettings, Preset  # noqa: TC001
from redsun.errors import BuildError, ConfigurationError, ConfigurationInUse, HookError
from redsun.injection import Registry, rejected, satisfying
from redsun.log import SessionFileHandler, add_handler, remove_handler, set_level
from redsun.path_provider import SessionPathProvider
from redsun.ports import WiringError
from redsun.registry import (
    CallbackType,
    DeviceMapping,
    SessionConfig,
)

from .. import _structural
from .._catalog import require_tiled, start_catalog
from .._config import (
    ComponentEntry,
    SessionFile,
    Source,
    StorageConfig,
    as_sources,
    frontends,
    label,
    load,
    validate_session,
)
from .._hooks import (
    HookFailure,
    HookGroup,
    Many,
    distinct,
    entries_by_point,
    provider_from_file,
    refuse_ambiguous,
    refuse_crowded,
    refuse_misfits,
    refuse_unknown_points,
)
from .._settings import Settings
from .._structural import is_optional, without_none
from ..compute._future import Delivery
from ..injection._provides import (
    claim_shared,
    constant,
    read_shared,
    register_shared,
    shared_keys,
)
from ..injection._registry import SESSION
from ..services._process import interrupt_main_thread
from ..services._transports import CHANNEL_ACCESS, TRANSPORTS
from ._compute import SessionCompute, asks_for_pool, component_kinds, executor_params
from ._declarations import (
    Declaration,
    HookDeclaration,
    Layer,
    read,
    read_hooks,
    read_services,
    service_attributes,
)
from ._factories import (
    device_questions,
    factory,
    get_setup_params,
    injectable,
    provider,
    setup_call,
)
from ._frontend import Frontend
from ._layout import resolved_layout
from ._plugins import class_path_of, installed, load_providers
from ._profile import open_profile
from ._protocols import (
    AttachableComponent,
    BuildableSession,
    HasAsyncShutdown,
    HasSetup,
    HasShutdown,
    NamedComponent,
    Serializable,
)
from ._questions import NoAnswer, answer, shape_of
from ._shortcuts import Binding, candidates, resolved_shortcuts
from ._stacks import read_stacks
from ._tree import index_devices
from ._wiring import NotBuilt, Wiring

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Collection, Iterable
    from contextlib import AbstractContextManager

    from ophyd_async.core import Device
    from tiled.server.simple import SimpleTiledServer
    from typing_extensions import TypeForm

    from redsun.compute import ProcessPoolSettings, ThreadPoolSettings
    from redsun.errors import PluginError
    from redsun.ports import Connection, Link, Unconnected
    from redsun.services import Service
    from redsun.view import Placement, WindowLayout

    from .._settings import JsonValue
    from ..compute._pool import Pool
    from ._declarations import Key
    from ._profile import ProfileKind
    from ._questions import Shape
    from ._stacks import Stack

__all__ = ["BuildStep", "Session"]

P = TypeVar("P")

CallbackCatalogue: TypeAlias = Mapping[str, CallbackType]
"""The key a component asks for to receive every document router the session built."""

HELD: Final[Mapping[object, str]] = {
    Settings: "redsun.Settings",
    SessionConfig: "redsun.SessionConfig",
    DeviceMapping: "redsun.DeviceMapping",
    SessionPathProvider: "redsun.path_provider.SessionPathProvider",
    CatalogAddress: "redsun.catalog.CatalogAddress",
    CallbackCatalogue: "Mapping[str, redsun.CallbackType]",
}
"""The types the session registers under its own name, by the name a user looks them up by."""

SAVED_SHORTCUTS: Final = "shortcuts"
"""The settings key holding the keys the user changed, by command."""


logger = logging.getLogger("redsun")


ORDER: Final[dict[Layer, int]] = {Layer.DEVICE: 0, Layer.PRESENTER: 1, Layer.VIEW: 2}
"""The order the layers are built in, which is the order they may depend in."""


class BuildStep(StrEnum):
    """The steps a build reports to whatever is watching it, in the order it runs them.

    A `during_build` hook is told each one as it starts. A member is a `str`,
    so it compares equal to its name, and `len(BuildStep)` counts the steps
    for a progress display. `Session.build` runs two steps before the first
    of these, reading the configuration and starting the toolkit's runtime,
    and reports neither.
    """

    SERVICES = "services"
    """Start the services the devices talk to."""

    DEVICES = "devices"
    """Build the devices."""

    CONNECT = "connect"
    """Connect every device that connects at start, to a simulated backend under `mock`."""

    REGISTRY = "registry"
    """Open the registry the components are built from, and fill it with the shared values."""

    PRESENTERS = "presenters"
    """Build the presenters."""

    VIEWS = "views"
    """Build the views."""

    SETUP = "setup"
    """Hand every component what another component owns."""

    SEAL = "seal"
    """Check what was built, and close the session to further building."""

    WIRING = "wiring"
    """Connect each signal to the slots that ask for it."""

    PRESENTATION = "presentation"
    """Put the views where the frontend shows them."""

    REPORT = "report"
    """Log what the build made, counted against what was declared."""


CONNECT_TIMEOUT: Final = 10.0
"""Seconds the build waits for each device it connects."""

SHUTDOWN_TIMEOUT: Final = 5.0
"""Seconds `shutdown` waits for each coroutine it ends, such as an async `shutdown` method."""

BACKEND_HOLDERS: Final[weakref.WeakSet[Session]] = weakref.WeakSet()
"""Sessions using `psygnal`'s async backend, which they share."""


def unaccepted(cls: type, entry: Mapping[str, object]) -> list[str]:
    """Return the keys of *entry* that *cls* would refuse to be built from.

    The constructor's parameters decide this, not the keys the configuration
    carried. A component serializes every parameter it has, including one
    that took its default and that no source named, and that key is correct.
    A constructor taking `**kwargs` accepts anything, so it refuses none.
    """
    # names alone: evaluating an annotation the build never reads could raise
    params = inspect.signature(cls).parameters
    if any(p.kind is p.VAR_KEYWORD for p in params.values()):
        return []
    return sorted(set(entry) - {name for name in params if name != "name"})


def silent(step: str) -> None:
    """Take a build step's name and do nothing with it.

    What a session reports progress to when no hook asked for it.
    """


class Session(BuildableSession):
    """One running application, whose components are declared as annotations.

    ```python
    class MyApp(QtSession):
        config = "session.yaml"

        stage: AsDevice[MyStage]
        motor_ctrl: AsPresenter[MotorPresenter]
        motor_widget: Annotated[AsView[MotorView], Declare(step_size=5.0)]

        def wire(self) -> Iterator[Link]:
            yield self.motor_ctrl.sig_moved, self.motor_widget.update
    ```

    An annotation is a declaration only if it names a layer, so a session may
    hold ordinary attributes alongside its components. The attribute name is
    both the component name and its configuration key; `Alias` and `FromConfig`
    override each. Reading a declared attribute on a built session gives the
    instance, typed by its annotation.

    A component that failed to build is set on nothing, so reading its name
    raises `AttributeError` rather than answering `None`. Inside `wire` it
    reads as a stand-in instead, and a link naming it is skipped with a
    warning.
    """

    __slots__ = (
        "__dict__",
        "__weakref__",
        "_answered",
        "_baseline",
        "_built_components",
        "_built_without",
        "_callbacks",
        "_catalog",
        "_class_counts",
        "_compute",
        "_config",
        "_declarations",
        "_device_index",
        "_devices",
        "_failed",
        "_failed_hooks",
        "_failed_services",
        "_file",
        "_filled",
        "_hooks",
        "_is_built",
        "_merged",
        "_names",
        "_not_served",
        "_not_set_up",
        "_path_provider",
        "_profile",
        "_registry",
        "_releases",
        "_report",
        "_reported_saved_shortcuts",
        "_reported_shortcuts",
        "_services",
        "_session_config",
        "_settings",
        "_shared",
        "_shared_values",
        "_shortcut_overrides",
        "_skipped_hooks",
        "_stacks",
        "_stop_lock",
        "_stop_requested",
        "_storage",
        "_transport",
        "_unresolved_services",
        "_window_layout",
        "_wiring",
    )

    config: ClassVar[Source | Sequence[Source] | None] = None
    """The configuration this session is declared with.

    One source or several, each a path to a YAML file or a mapping already in
    hand. Several layer in the order given, and a subclass's layer over its
    bases', so a base holds what every session of an instrument shares and a
    subclass holds what makes it that session.
    """

    compute: ClassVar[Preset | ComputeSettings | None] = None
    """The `compute` section of this session: a preset word or a mapping.

    The session file's `compute` section wins over it, key by key.
    """

    providers: ClassVar[list[type]] = []
    """The shared services this session installs before any component.

    Each is an ordinary class whose methods marked with
    `redsun.provides` put values in the session for components to
    ask for by type. A provider has no name, no layer and no wiring.
    """

    hook_points: ClassVar[Mapping[str, type | Many]] = {}
    """The points this session calls a hook at, by the protocol each demands.

    A point takes one provider, or any number when its protocol is wrapped in
    [`Many`][redsun.Many].

    Empty here: every hook point belongs to a toolkit, so a toolkit session
    such as `redsun.qt.QtSession` names its own.
    """

    frontend: ClassVar[type[Frontend]] = Frontend
    """The toolkit this session is built against.

    Set by subclassing, as `redsun.qt.QtSession` does. The
    default attaches nothing and constrains no view.
    """

    def __init__(
        self,
        config: Source | Sequence[Source] | None = None,
        *,
        log_level: int | str | None = None,
        profile: ProfileKind | None = None,
        profile_dir: str | Path | None = None,
    ) -> None:
        """Prepare an empty session, to be filled by `build`.

        *config* layers over whatever the class declares rather than replacing
        it, so a caller naming one key changes that key and leaves the rest.
        *log_level*, a `logging` constant or its name, sets the `redsun`
        logger's level; `None` leaves it as it is.

        *profile* records where the session spends its time, with
        `pyinstrument` from the `profile` extra: `"start"` up to the end of
        `build`, `"run"` up to `shutdown`. The profile is an HTML file named
        after the run's log file, under `profiles/<session>` beside the logs,
        keeping the most recent runs; *profile_dir* puts it in that folder
        instead and keeps everything. Only the thread the session is made on
        is sampled: device connections, plans and services show as waits or
        not at all.

        Raises
        ------
        ValueError
            If *profile* is neither `"start"` nor `"run"`.
        TypeError
            If *profile_dir* is given without *profile*.
        ImportError
            If *profile* is given and `pyinstrument` is not installed.
        """
        recording = open_profile(profile, profile_dir)
        if log_level is not None:
            set_level(log_level)
        self._config = config
        self._file: SessionFile | None = None
        # the sources merged as written, which is what saving writes: the
        # model holds the transport and the hooks in another shape
        self._merged: dict[str, Any] = {}
        self._window_layout: WindowLayout | None = None
        self._shortcut_overrides: dict[str, tuple[str, ...]] = {}
        self._reported_saved_shortcuts: set[str] = set()
        self._reported_shortcuts: set[str] = set()
        self._hooks: dict[str, tuple[object, ...]] | None = None
        self._report: Callable[[str], None] = silent
        self._releases = ExitStack()
        self._declarations: dict[str, Declaration] = {}
        self._stacks: dict[str, Stack] = {}
        self._class_counts: Counter[type] = Counter()
        self._services: dict[str, Service] = {}
        self._failed_services: dict[str, BaseException] = {}
        self._unresolved_services: dict[str, PluginError] = {}
        self._transport = CHANNEL_ACCESS
        self._devices: dict[str, Device] = {}
        self._device_index: dict[str, Device] = {}
        # what the build could not make, by component name, so that a
        # component built from one of them is skipped rather than refused
        self._failed: dict[str, BaseException] = {}
        # the keywords each device was built without, and the service of each
        self._built_without: dict[str, dict[str, str]] = {}
        self._failed_hooks: list[HookFailure] = []
        self._skipped_hooks: set[int] = set()
        self._answered: set[str] = set()
        self._baseline: dict[str, Mapping[str, object]] = {}
        self._session_config = SessionConfig()
        self._storage: StorageConfig | None = None
        self._path_provider: SessionPathProvider | None = None
        self._catalog: SimpleTiledServer | None = None
        self._callbacks: dict[str, CallbackType] = {}
        self._built_components: dict[str, object] = {}
        # a component whose setup could not run: kept, and named in the report
        self._not_set_up: dict[str, BaseException] = {}
        # a presenter a web frontend left out of its API: built and set up
        self._not_served: dict[str, BaseException] = {}
        self._names: dict[int, str] = {}
        self._wiring = Wiring(
            self._built_components, self._names, self._failed, self.frontend
        )
        self._settings: Settings | None = None
        self._registry: Registry | None = None
        self._compute: SessionCompute | None = None
        # the component sharing each key, carried across the layer steps so
        # that a presenter and a view offering one type still clash
        self._shared: dict[Key, str] = {}
        self._filled: dict[object, object] = {}
        self._shared_values: list[tuple[str, object]] = []
        self._is_built = False
        # reentrant: a frontend's request_stop calls this one while holding it
        self._stop_lock = threading.RLock()
        self._stop_requested = False
        self._profile = recording
        if recording is not None:
            # started last, so a refused keyword leaves nothing running; its
            # stop registered first, so it runs last: a run profile holds
            # every release, and a build that raises still writes its profile
            recording.start()
            self.on_release(self._stop_profile)

    @classmethod
    def from_config(
        cls,
        source: Source | Sequence[Source],
        *,
        log_level: int | str | None = None,
        profile: ProfileKind | None = None,
        profile_dir: str | Path | None = None,
    ) -> Self:
        """Return a session described entirely by *source*.

        Every component the configuration names is declared, its layer coming
        from the section it appears under, so a session needs no class
        of its own. The `frontend` key chooses the class to build
        on; naming none builds on this one, which is what a session with no
        toolkit wants.

        The session comes back unbuilt, so that whatever the configuration
        cannot say is still said in Python before `build` runs.

        Raises
        ------
        ConfigurationError
            If the configuration does not name the session: with no class of
            its own, it has no class name to fall back on.
        ValueError
            If the configuration names a frontend no session is built
            against.
        ImportError
            If it names one whose packages are not installed.
        TypeError
            If it names one this session is not built against.
        """
        config = load(source)
        if not config.get("session"):
            raise ConfigurationError(
                [label(s) for s in as_sources(source)],
                ["session: a session built with from_config must name itself"],
            )
        session = base_for(cls, config.get("frontend"))(
            config, log_level=log_level, profile=profile, profile_dir=profile_dir
        )
        # base_for returns cls, or a frontend's subclass when cls is Session itself
        return cast("Self", session)

    @property
    def services(self) -> Mapping[str, Service]:
        """The session's services, started or not."""
        return dict(self._services)

    @property
    def transport(self) -> str:
        """What the session's services speak, one for all of them.

        Named once under `services` in the configuration; `channel-access`
        when it names nothing.
        """
        return self._transport

    @property
    def devices(self) -> Mapping[str, Device]:
        """The declared devices that built successfully.

        Ask for [`DeviceMapping`][redsun.DeviceMapping] to reach the devices
        below them too.
        """
        return dict(self._devices)

    @property
    def presenters(self) -> Mapping[str, NamedComponent]:
        """The presenters that built successfully."""
        return self._built(Layer.PRESENTER)

    @property
    def views(self) -> Mapping[str, AttachableComponent]:
        """The views that built successfully, ready for a frontend to attach."""
        return self._built(Layer.VIEW)

    @property
    def view_arguments(self) -> Mapping[str, object]:
        """What the session passes every view's constructor, besides its name.

        Nothing here. A session bound to a toolkit passes what its views are
        built with, by keyword.
        """
        return {}

    @property
    def declarations(self) -> Mapping[str, Declaration]:
        """The declarations collected from the class."""
        return dict(self._declarations)

    @property
    def settings(self) -> Settings:
        """What this session remembers about how one user likes to run it.

        Per user and per machine rather than part of the session file, and
        registered in the registry, so an action asks for it by type.

        Raises
        ------
        RuntimeError
            If read before `build`, which is where it is opened.
        """
        if self._settings is None:
            raise RuntimeError("Call build() before reading the settings")
        return self._settings

    @property
    def pool_settings(
        self,
    ) -> Mapping[
        tuple[type[Pool], str | None], ThreadPoolSettings | ProcessPoolSettings
    ]:
        """The settings of each pool a component asked for, by pool class and group.

        A shared pool has no group; a process pool is grouped under the name of
        the component it serves.

        Empty before the build's registry step, after `shutdown`, and for a
        session whose components ask for no executor.
        """
        return {} if self._compute is None else dict(self._compute.settings)

    @property
    def is_built(self) -> bool:
        """Whether `build` has completed."""
        return self._is_built

    def _sources(self) -> list[Source]:
        """Every configuration source this session layers, outermost last.

        A class contributes what its own body declares, so a subclass layers
        over its bases rather than replacing them, and the sources given to
        the constructor come last.
        """
        found: list[Source] = []
        for klass in reversed(type(self).__mro__):
            if (compute := klass.__dict__.get("compute")) is not None:
                found.append({"compute": compute})
            if (remote := klass.__dict__.get("remote")) is not None:
                found.append({"remote": remote})
            found.extend(as_sources(klass.__dict__.get("config")))
        return found + as_sources(self._config)

    def _configuration(self) -> SessionFile:
        """Merge every source this session layers and validate the result, once.

        The result is kept, so that a subclass needing it before the
        components are built does not read the files a second time.
        """
        if self._file is None:
            sources = self._sources()
            if len(sources) > 1:
                logger.debug(
                    f"Reading configuration from {len(sources)} sources, in order:"
                )
                for number, source in enumerate(sources, start=1):
                    logger.debug(f"  {number}. {label(source)}")
            self._merged = load(sources)
            self._file = validate_session(sources, self._merged)
        return self._file

    @property
    def hooks(self) -> Mapping[str, tuple[object, ...]]:
        """The hook providers this session installs at each point it calls, built once.

        Every point is there, with its providers in the order they run: those
        the class declares, then those the configuration lists. A provider
        that failed is no longer among them. A subclass firing a point reads
        this rather than resolving again, so that every point of one build
        acts on one set of providers. A provider with a `shutdown` method is
        shut down with the session, once however many points it serves, the
        last built first.

        Raises
        ------
        HookError
            If a point taking one provider is given several, a provider cannot
            be built, or one does not implement the protocol its point calls.
        """
        if self._hooks is None:
            self._hooks = self._resolve_hooks(self._configuration().hooks)
        return self._hooks

    def _resolve_hooks(self, groups: list[HookGroup]) -> dict[str, tuple[object, ...]]:
        """Build the providers this class declares and *groups* name, by hook point.

        Raises
        ------
        HookError
            If *groups* name a point this class does not call, a short name
            `redsun` does not list, or one provider twice with the same keys,
            a point taking one provider is given several, a provider cannot
            be built, or one does not implement the protocol its point calls.
        """
        points = self.hook_points
        owner = type(self).__name__
        refuse_unknown_points(groups, points, owner)
        refuse_ambiguous(groups, class_path_of)
        declared = read_hooks(type(self), points)
        listed = entries_by_point(groups)
        sources = {
            moment: (*declared.get(moment, ()), *listed.get(moment, ()))
            for moment in points
        }
        refuse_crowded(sources, points, owner)
        built = {
            id(source): self._build_hook(source, owner)
            for source in distinct(chain.from_iterable(sources.values()))
        }
        resolved = {
            moment: tuple(
                built[id(source)] for source in named if built[id(source)] is not None
            )
            for moment, named in sources.items()
        }
        refuse_misfits(resolved, points)
        return resolved

    def _build_hook(
        self, source: HookDeclaration | HookGroup, owner: str
    ) -> object | None:
        """Construct the provider a class declaration or a file entry names.

        One that cannot be imported or constructed is logged and recorded as
        skipped, and `None` stands in for it.
        """
        try:
            match source:
                case HookDeclaration():
                    return provider_from_class(source, owner)
                case HookGroup():
                    return provider_from_file(source, class_path_of(source.provider))
        except HookError as e:
            name = (
                source.cls.__name__
                if isinstance(source, HookDeclaration)
                else source.provider
            )
            logger.error("Hook provider %s is skipped: %s", name, e, exc_info=e)
            self._failed_hooks.append(HookFailure(name, tuple(source.moments), e))
            return None

    def skip_hook(self, provider: object, point: str, reason: BaseException) -> None:
        """Drop *provider* from every hook point after it failed at *point*.

        The failure is logged with its traceback and listed in the build
        summary. The provider is called at no later point and is not shut
        down, so what it changed before it failed stays. A frontend calls
        this where it calls a hook point itself;
        [`call_hooks`][redsun.Session.call_hooks] does it for a point whose
        providers return nothing.
        """
        if self._was_skipped(provider):
            return
        name = type(provider).__name__
        served = tuple(
            moment
            for moment, installed in self.hooks.items()
            if any(other is provider for other in installed)
        )
        logger.error(
            "Hook provider %s failed at '%s' and is skipped; it is not shut down, "
            "so what it changed before stays",
            name,
            point,
            exc_info=reason,
        )
        self._failed_hooks.append(HookFailure(name, served or (point,), reason))
        self._skipped_hooks.add(id(provider))
        self._hooks = {
            moment: tuple(other for other in installed if other is not provider)
            for moment, installed in self.hooks.items()
        }

    def _was_skipped(self, provider: object) -> bool:
        """Return whether *provider* failed at a hook point and was dropped."""
        return id(provider) in self._skipped_hooks

    def call_hooks(self, point: str, call: Callable[[Any], None]) -> None:
        """Call *call* with each provider installed at *point*, in order.

        A provider for which *call* raises is skipped, as
        [`skip_hook`][redsun.Session.skip_hook] describes, and the next one
        is called.
        """
        for hook in self.hooks[point]:
            # the tuple was read before a provider skipped in this loop left it
            if self._was_skipped(hook):
                continue
            try:
                call(hook)
            except Exception as e:  # noqa: BLE001 - reported by skip_hook
                self.skip_hook(hook, point, e)

    @property
    def name(self) -> str:
        """What this session is called.

        The configuration's `session`, or this session's own class name when
        the configuration says nothing.
        """
        # the class name differs between sessions where a fixed default would not
        return self._configuration().session or type(self).__name__

    @property
    def storage(self) -> StorageConfig:
        """The session's storage configuration.

        Raises
        ------
        RuntimeError
            If read before `build`.
        """
        if self._storage is None:
            raise RuntimeError("Call build() before reading storage")
        return self._storage

    @property
    def path_provider(self) -> SessionPathProvider:
        """The session's path provider, shared by every device taking one.

        Raises
        ------
        RuntimeError
            If read before `build`.
        """
        if self._path_provider is None:
            raise RuntimeError("Call build() before reading path_provider")
        return self._path_provider

    def make_registry(self) -> Registry:
        """Return the registry this session builds its components out of, one per session.

        A session owning an application of its own overrides this to share
        its registry with that application.
        """
        return Registry(self._answer_outside_build)

    def _answer_outside_build(self, key: object) -> tuple[object] | None:
        """Answer a protocol question asked from outside the build.

        Nothing is answered before the build finishes, while components are
        still being built or wired. `None` when nothing answers.
        """
        if not self._is_built or (found := shape_of(key)) is None:
            return None
        shape, protocol = found
        built = {
            d.name: d.instance for d in self._components() if d.instance is not None
        }
        try:
            value, _ = answer(
                shape,
                protocol,
                SESSION,
                built,
                self._shared_values,
                "a question from a command",
            )
        except NoAnswer:
            return None
        return (value,)

    def _share(
        self, registry: Registry, providers: Mapping[str, ComponentEntry]
    ) -> None:
        """Build the shared services this session installs, before any component.

        A provider owns no name, no layer and no wiring. It exists to put
        values in the registry, through methods marked with
        `redsun.provides`, and its own constructor is filled from
        the registry like anything else.
        """
        classes: dict[str, type] = {cls.__name__: cls for cls in self.providers}
        classes.update(load_providers(providers))
        for name, cls in classes.items():
            params = injectable(cls, {}, binds_name=False)
            refuse_unanswered(registry, name, params)
            instance = registry.call(provider(cls, name))
            shared = register_shared(registry, instance, cls, name, self._shared)
            self._shared_values.extend((name, value) for value in shared)

    def build(self) -> Self:
        """Run each step of `BuildableSession` in turn, announcing all but two.

        Devices are built first and on their own; one that fails is logged
        and skipped. The components follow in layer order, and within a layer
        in the order they are built from one another.

        A session built against a toolkit fills `start_runtime` and
        `present` rather than overriding this method.
        `read_configuration` and `start_runtime` run before the span opens and
        are not announced. A step that raises stops the build: the exception
        is logged, and `shutdown` gives back what the finished steps took
        before the exception leaves.

        Raises
        ------
        RuntimeError
            If called while a worker process starts, which runs again a script
            not guarded by `if __name__ == "__main__":`.
        """
        # shortcut: private _inheriting, what multiprocessing's own check of an unguarded script reads; replace it if the standard library offers a public sign
        if getattr(multiprocessing.current_process(), "_inheriting", False):
            raise RuntimeError(
                "Session.build ran inside a worker process; start the session "
                "under 'if __name__ == \"__main__\":'"
            )
        if self._is_built:
            logger.warning("Session already built, skipping rebuild")
            return self
        with self._stop_lock:
            self._stop_requested = False
        try:
            self.read_configuration()
            self.start_runtime()
            # a hook watching the build is a toolkit object, which cannot exist
            # before the runtime that shows it
            with self.open_span() as report:
                self._report = report
                runs = {
                    BuildStep.SERVICES: self.start_services,
                    BuildStep.DEVICES: self.build_devices,
                    BuildStep.CONNECT: self.connect_built_devices,
                    BuildStep.REGISTRY: self.open_registry,
                    BuildStep.PRESENTERS: self.build_presenters,
                    BuildStep.VIEWS: self.build_views,
                    BuildStep.SETUP: self.setup_components,
                    BuildStep.SEAL: self.seal,
                    BuildStep.WIRING: self.apply_wiring,
                    BuildStep.PRESENTATION: self.present,
                    BuildStep.REPORT: self.log_summary,
                }
                for step in BuildStep:
                    self._report(step)
                    runs[step]()
        except Exception as e:
            logger.error("Build stopped: %s", e)
            self.shutdown()
            raise
        except BaseException:
            self.shutdown()
            raise
        self._is_built = True
        if self._profile is not None and self._profile.kind == "start":
            self._stop_profile()
        return self

    def request_stop(self) -> None:
        """Ask the session to stop, as Ctrl+C does, from any thread.

        `SIGINT` is raised in the main thread, so a session whose loop stops
        on Ctrl+C stops on it. Only the first call of a build has an effect,
        and a call once `shutdown` started has none.
        A request made before the build finished leaves the build as
        `KeyboardInterrupt`, after `shutdown` gave back what the finished
        steps took.
        """
        with self._stop_lock:
            if self._stop_requested:
                return
            self._stop_requested = True
            interrupt_main_thread()

    def open_span(self) -> AbstractContextManager[Callable[[str], None]]:
        """Return the span the build announces its steps to.

        By default this yields the reporter already in place, which does
        nothing.
        """
        return nullcontext(self._report)

    def on_release(self, release: Callable[[], None]) -> None:
        """Register how to give something back, as the step takes it.

        `shutdown` runs the releases registered so far, so a build that
        stopped halfway gives back only what it took. A release that raises
        is logged as it raises, while the session's log files are still open.
        """
        self._releases.callback(logged(release))

    def read_configuration(self) -> None:
        """Merge the sources, install the hooks, read the declarations, open the logs."""
        config = self._read()
        self._open_storage(config)
        # registered after the logs, so a provider's teardown is still logged
        for hook in distinct(chain.from_iterable(self.hooks.values())):
            if isinstance(hook, HasShutdown):
                self.on_release(partial(self._shut_down_hook, hook))

    def _read(self) -> SessionFile:
        """Read the sources and the declarations as the build does, with no effect.

        Everything `read_configuration` does before it opens the logs: the
        hook providers are built, the declarations and services read, and a
        catalog's need for `tiled` checked. Nothing is written and nothing
        starts.

        Raises
        ------
        ConfigurationError
            If the merged configuration has a value a session refuses.
        HookError
            If the hooks are installed at a point the session does not call.
        TypeError
            If a declaration, a stack or a service is refused as a whole.
        RuntimeError
            If the configuration keeps a catalog and its packages are not installed.
        """
        installed.cache_clear()
        config = self._configuration()
        self._refuse_foreign_sections(config)
        self._log_hooks()
        self._set_configuration(config, self.name)
        self._declarations = read(type(self), config, self.frontend)
        self._read_stacks(config)
        self._window_layout = self._declared_layout(config)
        self._shortcut_overrides = self._read_shortcuts(config)
        for declaration in self._declarations.values():
            if declaration.refusal is not None:
                self._skip(declaration, declaration.refusal)
        self._count_classes()
        # read only classes, so a mistake is reported before anything starts
        components = self._components()
        self._refuse_component_values(components)
        self._check_layers(components)
        if config.storage is not None and config.storage.catalog is not None:
            require_tiled()
        self._read_services(config)
        return config

    def _refuse_foreign_sections(self, config: SessionFile) -> None:
        """Refuse a section of *config* that only another frontend reads.

        Raises
        ------
        ConfigurationError
            Naming each section the configuration sets that the frontend lists
            in `foreign_sections`.
        """
        problems = [
            f"{section}: {self.frontend.__name__} does not read this section"
            for section in sorted(self.frontend.foreign_sections)
            if getattr(config, section) != SessionFile.model_fields[section].default
        ]
        if problems:
            raise ConfigurationError([label(s) for s in self._sources()], problems)

    def _read_stacks(self, config: SessionFile) -> None:
        """Read the stacks and declare their halves beside the other declarations.

        Raises
        ------
        TypeError
            If a half's name is one the session declares already.
        """
        self._stacks, halves = read_stacks(type(self), config, self.frontend)
        for stack in self._stacks.values():
            clash = sorted(stack.roles.keys() & self._declarations.keys())
            if clash:
                raise TypeError(
                    f"stack {stack.name!r} of {type(self).__qualname__} makes "
                    f"{listed(clash)}, which the session declares already"
                )
        clash = sorted(halves.keys() & self._declarations.keys())
        if clash:
            raise TypeError(
                f"a stack of {type(self).__qualname__} makes {listed(clash)}, "
                "which the session declares already"
            )
        self._declarations.update(halves)

    def _log_hooks(self) -> None:
        """Log the hook points a provider is installed at."""
        installed_at = [point for point, providers in self.hooks.items() if providers]
        if not installed_at:
            logger.debug("No hooks installed")
            return
        logger.debug("Hooks installed at:")
        for point in installed_at:
            logger.debug("  - %s", point)

    def _read_services(self, config: SessionFile) -> None:
        """Make the services the class and *config* declare, and hold each as an attribute.

        Raises
        ------
        TypeError
            If a service shares its name with a component.
        """
        self._transport = config.transport or CHANNEL_ACCESS
        self._services, self._unresolved_services = read_services(
            type(self), config.services, self._transport
        )
        clash = sorted(self._services.keys() & self._declarations.keys())
        if clash:
            raise TypeError(
                f"{type(self).__qualname__} names {listed(clash)} as both a "
                "service and a component"
            )
        for name, service in self._services.items():
            setattr(self, name, service)
        for name, attribute in service_attributes(type(self)).items():
            if name in self._services and not hasattr(type(self), attribute):
                setattr(self, attribute, self._services[name])

    def _open_storage(self, config: SessionFile) -> None:
        """Make the path provider *config* describes, and open the logs under it."""
        self._storage = StorageConfig() if config.storage is None else config.storage
        self._path_provider = SessionPathProvider(
            base_dir=self._storage.base_dir,
            session=self.name,
            max_digits=self._storage.max_digits,
        )
        self._wiring.path_provider = self._path_provider
        self._open_logs(self._path_provider)

    def window_layout(self) -> WindowLayout | None:
        """Return the layout this session's window starts with, or `None` to place each view where it asks.

        Override it to arrange the window. It is called once, while the
        configuration is read and before any component is built, so it names
        views rather than looking at them. A `layout` section in the session
        file replaces what it returns, whole. A view it leaves out goes where
        its placement asks.
        """
        return None

    def _declared_layout(self, config: SessionFile) -> WindowLayout | None:
        """Return the layout the file declares, or else the class, once the frontend has checked it.

        Raises
        ------
        ConfigurationError
            If the frontend cannot show the layout, naming where it was declared.
        """
        if config.layout is not None:
            layout: WindowLayout | None = config.layout.to_layout()
            where = [label(source) for source in self._sources()]
        else:
            layout = self.window_layout()
            where = [f"{type(self).__qualname__}.window_layout()"]
        if layout is None:
            return None
        problems = self.frontend.layout_problems(layout)
        if problems:
            raise ConfigurationError(where, problems)
        return layout

    def resolve_layout(self) -> WindowLayout:
        """Return the layout the window starts with: what the session declares, completed by its views' placements.

        A name the declared layout gives that no view placed in a region of
        the window answers to is left out, and logged.

        Raises
        ------
        BuildError
            If the configuration sets `strict` and the layout names such a view.
        """
        placements: dict[str, Placement | None] = {
            declaration.name: declaration.placement
            for declaration in self._view_declarations()
        }
        layout, dropped = resolved_layout(
            self._window_layout, placements, self.frontend
        )
        if dropped:
            message = (
                f"The window layout names {listed(dropped)}, which no view "
                "placed in a region of the window answers to"
            )
            if self._configuration().strict:
                raise BuildError(message)
            logger.warning("%s; left out", message)
        return layout

    def _read_shortcuts(self, config: SessionFile) -> dict[str, tuple[str, ...]]:
        """Return the file's `shortcuts`, each command's keys as the frontend writes them.

        Raises
        ------
        ConfigurationError
            If the frontend cannot read a key, naming its command.
        """
        overrides: dict[str, tuple[str, ...]] = {}
        problems: list[str] = []
        for command, given in config.shortcuts.items():
            overrides[command], refusals = self._read_keys(as_keys(given))
            problems += [f"shortcuts.{command}: {line}" for line in refusals]
        if problems:
            raise ConfigurationError(
                [label(source) for source in self._sources()], problems
            )
        return overrides

    def _read_keys(self, keys: Iterable[str]) -> tuple[tuple[str, ...], list[str]]:
        """Return the keys of *keys* the frontend reads, as it writes them, and why it refuses the others."""
        readable: list[str] = []
        refusals: list[str] = []
        for key in keys:
            problems = self.frontend.key_problems(key)
            refusals += problems
            if not problems:
                readable.append(self.frontend.canonical_key(key))
        return tuple(readable), refusals

    def resolve_shortcuts(self, extra: Sequence[Binding] = ()) -> list[Binding]:
        """Return the keys the window binds: what the components declare, then *extra*, settled.

        The components count in the order they are declared. A key the
        frontend cannot read is left out. The session file's `shortcuts`
        replace a command's keys first, then the keys the user saved with
        [`set_shortcuts`][redsun.Session.set_shortcuts]; a key two commands
        ask for in one place, the whole window or one view, stays with the
        command the user saved it for, or else the first. Every change is
        logged the first time it comes up.

        Raises
        ------
        BuildError
            If the configuration sets `strict` and a key had to be moved or
            left out. What the user's saved keys move or leave out is only
            logged.
        RuntimeError
            If the session is not built yet.
        """
        resolved, problems = self._settle_shortcuts(extra)
        if problems and self._configuration().strict:
            raise BuildError(shortcut_report(problems))
        new = [line for line in problems if line not in self._reported_shortcuts]
        if new:
            self._reported_shortcuts.update(new)
            logger.warning(shortcut_report(new))
        return resolved

    def _settle_shortcuts(
        self, extra: Sequence[Binding]
    ) -> tuple[list[Binding], list[str]]:
        """Return the bindings with every layer applied, and the conflicts settled on the way."""
        components = {
            name: declaration.instance
            for name, declaration in self._declarations.items()
            if declaration.kind in (Layer.PRESENTER, Layer.VIEW)
            and declaration.instance is not None
        }
        found, problems = candidates(
            components,
            views=set(self.views),
            view_coroutines=self.frontend.view_coroutines,
        )
        checked = []
        for binding in [*found, *extra]:
            keys, refusals = self._read_keys(binding.keys)
            problems += [f"{binding.command}: {line}; left out" for line in refusals]
            checked.append(replace(binding, keys=keys))
        saved, notes = self._saved_shortcuts({binding.command for binding in checked})
        resolved, settled, moved = resolved_shortcuts(
            checked, {**self._shortcut_overrides, **saved}, saved
        )
        self._note_saved_shortcuts(notes + moved)
        return resolved, problems + settled

    def _saved_shortcuts(
        self, known: Collection[str]
    ) -> tuple[dict[str, tuple[str, ...]], list[str]]:
        """Return the keys the user saved for the commands in *known*, and a line per entry left out."""
        stored = self.settings.get(SAVED_SHORTCUTS, {})
        notes: list[str] = []
        saved: dict[str, tuple[str, ...]] = {}
        if not isinstance(stored, dict):
            notes.append(f"the saved keys are not a mapping: {stored!r}")
            stored = {}
        for command, keys in stored.items():
            if command not in known:
                notes.append(f"{command}: no such command in this session")
                continue
            if not isinstance(keys, list) or not all(isinstance(k, str) for k in keys):
                notes.append(f"{command}: saved keys {keys!r} are not a list of keys")
                continue
            readable, refusals = self._read_keys(keys)
            if refusals:
                # a half-read entry would unbind what the user meant to keep
                notes += [f"{command}: {line}" for line in refusals]
                continue
            saved[command] = readable
        return saved, notes

    def _note_saved_shortcuts(self, notes: Sequence[str]) -> None:
        """Log each line about the user's saved keys the first time it comes up."""
        new = [note for note in notes if note not in self._reported_saved_shortcuts]
        if new:
            self._reported_saved_shortcuts.update(new)
            logger.warning(
                "Saved keyboard shortcuts (%s):\n%s",
                self.settings.path,
                "\n".join(f"  {note}" for note in new),
            )

    def set_shortcuts(self, changes: Mapping[str, Sequence[str]]) -> None:
        """Save the user's keys for the commands in *changes*, an empty list for none.

        The keys apply over the session file's from the next
        [`resolve_shortcuts`][redsun.Session.resolve_shortcuts] on, in this
        session and the next. Saved keys of other commands are kept.

        Raises
        ------
        ValueError
            If a command is given a string, more than two keys or a key the
            frontend cannot read; nothing is saved then.
        RuntimeError
            If the session is not built yet.
        """
        problems: list[str] = []
        written: dict[str, JsonValue] = {}
        for command, keys in changes.items():
            # a string is a sequence of one-letter keys, never what was meant
            if isinstance(keys, str):
                problems.append(f"{command}: give a list of keys, not {keys!r}")
                continue
            if len(keys) > 2:
                problems.append(f"{command}: {len(keys)} keys, at most two")
            readable, refusals = self._read_keys(keys)
            problems += [f"{command}: {line}" for line in refusals]
            written[command] = [*readable]
        if problems:
            raise ValueError("; ".join(problems))
        stored = self.settings.get(SAVED_SHORTCUTS, {})
        kept = stored if isinstance(stored, dict) else {}
        self.settings.set(SAVED_SHORTCUTS, {**kept, **written})

    def reset_shortcuts(self) -> None:
        """Forget every key the user saved, so the session file's and the components' apply."""
        self.settings.set(SAVED_SHORTCUTS, {})

    def _count_classes(self) -> None:
        """Count the components declaring each class, naming those declared twice."""
        components = self._components()
        self._class_counts = Counter(d.cls for d in components)
        for cls, count in self._class_counts.items():
            if count > 1:
                logger.debug(
                    "%s is declared as %s; it can only be injected by name",
                    cls.__name__,
                    ", ".join(d.name for d in components if d.cls is cls),
                )

    def _open_logs(self, path_provider: SessionPathProvider) -> None:
        """Write this run's records to the session's log files, under its root.

        Application records go to one file and each launched service's to its
        own, so a noisy service rotates only its own file. The files follow the
        root when *path_provider* moves it, and close in a release, after
        everything the build took once they were open.
        """
        root = path_provider.base_dir
        application = SessionFileHandler(self.name, root=root)
        if self._profile is not None:
            self._profile.follow(application)
        handlers: dict[str | None, SessionFileHandler] = {None: application}
        for name, service in self._services.items():
            if service.launched:
                handlers[name] = SessionFileHandler(
                    self.name, name, application.run, root=root
                )
        for owner, handler in handlers.items():
            add_handler(handler, owner)

        def move(root: Path) -> None:
            for handler in handlers.values():
                handler.move(root)

        def close() -> None:
            path_provider.sig_base_dir_changed.disconnect(move)
            for owner, handler in handlers.items():
                remove_handler(handler, owner)
                handler.close()

        path_provider.sig_base_dir_changed.connect(move)
        self.on_release(close)

    def start_runtime(self) -> None:
        """Put in place what a component may not be constructed without.

        The async backend, which a coroutine slot cannot be connected
        without. A session bound to a toolkit makes the toolkit's objects here
        as well, before the first component exists and before anything can
        watch the build.
        """
        set_async_backend()
        BACKEND_HOLDERS.add(self)
        self.on_release(self._release_async_backend)

    def _release_async_backend(self) -> None:
        BACKEND_HOLDERS.discard(self)
        if not BACKEND_HOLDERS:
            clear_async_backend()

    def open_registry(self) -> None:
        """Open the registry the components are built out of, and fill it.

        The settings and the shared services come first and the questions
        the components ask are answered next, so that everything a
        constructor may reach for is registered before the first one runs.
        """
        registry = self.make_registry()
        self._registry = registry
        self._settings = Settings.for_session(self.name)
        registry.register(Settings, constant(self._settings), owner=SESSION)
        self._device_index = index_devices(self._devices.values())
        self._register_framework_values(registry, lambda: dict(self._device_index))
        self._share(registry, self._configuration().providers)
        for declaration in self._components():
            self._claim(registry, declaration)
        self._compute = SessionCompute(
            self._configuration().compute,
            Delivery(self.frontend.results_thread, threading.current_thread()),
            registry,
        )
        self._compute.register(
            {d.name: component_kinds(d.cls) for d in self._components()},
            {d.name: d.workers for d in self._components() if d.workers is not None},
        )
        # registered before the pools' teardown, so it runs after it; it
        # changes nothing when no pool started
        self.on_release(self._compute.limits.restore)
        self.on_release(registry.close)
        self.on_release(self._compute.watchdog.stop)

    def seal(self) -> None:
        """Check what was built, then close the session to further building."""
        self._set_components(
            {
                declaration.name: declaration.instance
                for declaration in self._components()
                if declaration.instance is not None
            }
        )
        self._baseline = self._serialized()

    def apply_wiring(self) -> None:
        """Make the links the class yields, then those the file lists, then its pairs.

        Each view of a stack is paired with the stack's presenter last. A link
        made already is not made again.

        Raises
        ------
        WiringError
            If `wire` yields nothing iterable, a link that cannot be made, or
            a pairing, or a stack's view, that connects nothing.
        """
        stand_ins = {
            attribute: name
            for name in self._failed
            if name in self._declarations
            for attribute in self._held_as(self._declarations[name])
        }
        for attribute, name in stand_ins.items():
            setattr(self, attribute, NotBuilt(name))
        unbuilt_roles: list[tuple[object, str]] = []
        try:
            self._hold_stacks(unbuilt_roles)
            links = self.wire()
            if links is None:
                raise WiringError(
                    f"{type(self).__name__}.wire returned nothing; it yields "
                    "each link as a signal and a slot"
                )
            for signal, slot in links:
                self._wiring.link(signal, slot)
        finally:
            for attribute in stand_ins:
                delattr(self, attribute)
            for held, role in unbuilt_roles:
                delattr(held, role)
        for source, targets in self._configuration().wiring.items():
            for target in [targets] if isinstance(targets, str) else targets:
                self._wiring.link_paths(source, target)
        for first, second in self._configuration().pairs:
            self._wiring.link_pair(first, second)
        for stack in self._stacks.values():
            for view in stack.views.values():
                self._wiring.link_pair(view, stack.presenter)
        self._warn_unused()
        self._warn_interchangeable()

    def _hold_stacks(self, unbuilt_roles: list[tuple[object, str]]) -> None:
        """Put an instance of each stack class on the session, holding its halves.

        A half that was not built is held as a stand-in, recorded in
        *unbuilt_roles* so the caller can remove it after wiring.
        """
        for stack in self._stacks.values():
            held = stack.cls()
            for half, role in stack.roles.items():
                built = self._declarations[half].instance
                setattr(held, role, NotBuilt(half) if built is None else built)
                if built is None:
                    unbuilt_roles.append((held, role))
            setattr(self, stack.attribute, held)

    def present(self) -> None:
        """Assemble what was built into whatever shows it.

        Nothing here: a session bound to no toolkit shows nothing, which is
        what a headless test wants. One bound to a toolkit puts its views
        where each asks to be.
        """

    def log_summary(self) -> None:
        """Log what the build made, counted against what was declared.

        Raises
        ------
        BuildError
            If the configuration sets `strict` and a component could not be
            built or set up, a service did not start, or a hook provider was
            skipped, naming each one and why.
        """
        summary = self._summarise_build()
        missing = {
            "components": [
                *self._failed.items(),
                *self._not_set_up.items(),
                *self._not_served.items(),
            ],
            "services": list(self._failed_services.items()),
            "hooks": [(failure.name, failure.reason) for failure in self._failed_hooks],
        }
        if not any(missing.values()):
            logger.info(summary)
            return
        logger.warning(summary)
        if self._configuration().strict:
            reasons = "\n".join(
                f"  {name}: {reason}"
                for found in missing.values()
                for name, reason in found
            )
            what = " or ".join(kind for kind, found in missing.items() if found)
            raise BuildError(f"A strict session is missing {what}:\n{reasons}")

    def _summarise_build(self) -> str:
        """Return what the build made, counted against what was declared.

        A build that missed nothing is one line; one that did names what it
        could not make on a second.
        """
        counted = []
        for layer in Layer:
            declared = [d for d in self._declarations.values() if d.kind is layer]
            built = sum(1 for d in declared if d.instance is not None)
            counted.append(f"{built}/{len(declared)} {layer}s")
        summary = f"Session built: {', '.join(counted)}"
        for heading, names in (
            ("Not built", self._failed),
            ("Not set up", self._not_set_up),
            ("Not served", self._not_served),
        ):
            if names:
                named = ", ".join(
                    f"{name} ({self._declarations[name].kind}"
                    f"{', not connected' if isinstance(reason, ConnectionError) else ''})"
                    for name, reason in names.items()
                )
                summary += f"\n{heading}: {named}"
        if self._built_without:
            without = ", ".join(
                f"{name} ("
                + ", ".join(f"{k}: {s} not started" for k, s in left_out.items())
                + ")"
                for name, left_out in self._built_without.items()
            )
            summary += f"\nBuilt without: {without}"
        if self._failed_services:
            failed = ", ".join(f"{n} ({e})" for n, e in self._failed_services.items())
            summary += f"\nServices not started: {failed}"
        if self._failed_hooks:
            skipped = ", ".join(
                f"{failure.name} ({', '.join(failure.points)})"
                for failure in self._failed_hooks
            )
            summary += f"\nHooks skipped: {skipped}"
        if self._compute is not None:
            summary += "".join(f"\n{line}" for line in self._compute.summary())
        named_services = {
            s for d in self._declarations.values() for s in d.services.values()
        }
        used = {
            s
            for d in self._declarations.values()
            if d.instance is not None
            for s in d.services.values()
        }
        idle = named_services - used - self._failed_services.keys()
        unused = [name for name in self._services if name in idle]
        if unused:
            summary += "\nUnused: " + ", ".join(
                f"{name} (no device built)" for name in unused
            )
        return summary

    def wire(self) -> Iterable[Link]:
        """Yield the links of the session, each a signal and the slot it reaches.

        ```python
        def wire(self) -> Iterator[Link]:
            yield self.motor_ctrl.sig_moved, self.motor_widget.update
            yield self.stage.readback, self.motor_widget.on_reading
        ```

        A signal is a `psygnal` signal of a component, or a signal of an
        `ophyd-async` device, whose reading dictionary the slot is called
        with. A slot is a bound method marked with `slot`, which may be a
        coroutine function, and is delivered on the thread it declares, then
        the one its class declares, then the one the frontend gives it.

        [`links_between`][redsun.links_between] gives every link a pairing of
        two components makes, to `yield from`.

        Every component that built exists by the time this runs. One that
        failed reads as a stand-in, and a link naming it is skipped with a
        warning. Yields nothing by default.
        """
        return ()

    def _stop_profile(self) -> None:
        """Stop the profile and write it, named after this session."""
        # registered only where a profile exists; this narrows the type
        if self._profile is None:  # pragma: no cover
            return
        # the configuration may be unreadable; the profile still needs a name
        name = self._file.session if self._file is not None else None
        self._profile.stop(name or type(self).__name__)

    def shutdown(self) -> None:
        """Run every registered release, in the reverse of the order taken.

        Connections go first, so nothing is delivered to a component that is
        already finalizing. The releases follow: the `shutdown` method of
        every component that has one, then whatever a toolkit put in place.
        An async `shutdown` still running after 5 seconds (`SHUTDOWN_TIMEOUT`) is
        cancelled and logged, and the rest go on. Calling it a second time, or
        on a session that was never built, runs nothing: a release is dropped
        as it runs. What the build made is forgotten, so the session can be
        built again.

        Raises
        ------
        Exception
            The first error a release raised, once every release has run and
            the build is forgotten.
        """
        with self._stop_lock:
            # nothing is left to stop, and an interrupt would cut the releases short
            self._stop_requested = True
        self._is_built = False
        self.disconnect_all()
        try:
            self._releases.close()
        finally:
            self._forget_build()

    def _forget_build(self) -> None:
        """Drop what the build made, so the session can be built again."""
        self._hooks = None
        self._devices.clear()
        self._device_index.clear()
        self._failed.clear()
        self._built_without.clear()
        self._failed_hooks.clear()
        self._skipped_hooks.clear()
        self._answered.clear()
        self._callbacks.clear()
        self._not_set_up.clear()
        self._not_served.clear()
        self._built_components.clear()
        self._names.clear()
        self._shared.clear()
        self._filled.clear()
        self._shared_values.clear()
        self._registry = None
        self._compute = None
        logger.info("Session shut down")

    def serialize(self) -> dict[str, Any]:
        """Return the configuration that would rebuild this session.

        The merged configuration, holding the entry each built component
        asked for through `redsun.Serializable`. A component
        that implements none of it, that failed to build, or that asked for a
        key its constructor would refuse keeps the entry the session was
        built from, and no other component is affected by that.

        Layered sources are merged before anything is built, so what comes
        back is one flat configuration whatever the session was built from.
        """
        self._configuration()
        config = deepcopy(self._merged)
        for declaration in self._declarations.values():
            entry = self._entry_for(declaration)
            if entry is not None:
                if declaration.services.keys() == {"prefix"}:
                    entry["service"] = declaration.services["prefix"]
                elif declaration.services:
                    entry["services"] = dict(declaration.services)
                if not declaration.autoconnect:
                    entry["autoconnect"] = False
                section = config.setdefault(declaration.kind.section, {})
                section[declaration.name] = entry
        return config

    def write(self, path: str | Path) -> Path:
        """Write the configuration that would rebuild this session to *path*.

        One flat file whatever the session was built from, so it opens on its
        own with nothing to assemble first. Comments do not survive, the file
        being written rather than edited, and the keys come out in the order
        the merged configuration holds them.

        Raises
        ------
        ConfigurationInUse
            If *path* is a source this session was built from.
        """
        target = Path(path)
        if target.resolve() in self._source_paths():
            raise ConfigurationInUse(target)
        target.write_text(
            yaml.safe_dump(self.serialize(), sort_keys=False), encoding="utf-8"
        )
        logger.info("Wrote the configuration of '%s' to %s", self.name, target)
        return target

    def _source_paths(self) -> set[Path]:
        """Return the files this session was built from, resolved."""
        return {
            Path(source).resolve()
            for source in self._sources()
            if isinstance(source, (str, Path))
        }

    def has_changes(self) -> bool:
        """Whether any component asks to be written differently than at build.

        The session compares against what each component serialized once the
        build finished, not against the configuration it was built from.

        A value changed and changed back reads as unchanged, and a component
        that does not serialize itself never reports a change.
        """
        return self._serialized() != self._baseline

    def _serialized(self) -> dict[str, Mapping[str, object]]:
        """Return what each built component that serializes itself asks for.

        The keys are not checked against the constructor, as they are where
        `serialize` places an entry: a key that would be refused there still
        tells whether the component has changed.
        """
        found: dict[str, Mapping[str, object]] = {}
        for declaration in self._declarations.values():
            serializable = as_protocol(declaration.instance, Serializable)
            if serializable is not None:
                found[declaration.name] = serializable.serialize()
        return found

    def _entry_for(self, declaration: Declaration) -> dict[str, Any] | None:
        """Return the entry *declaration*'s component asks to be written.

        `None` where there is nothing to write, which leaves the entry the
        session loaded in place. One refused key discards the whole entry
        rather than only itself.
        """
        serializable = as_protocol(declaration.instance, Serializable)
        if serializable is None:
            return None
        entry = dict(serializable.serialize())
        refused = unaccepted(declaration.cls, entry)
        if not refused:
            return entry
        logger.warning(
            "'%s' tried to save %s, which %s does not accept; keeping the "
            "entry as loaded",
            declaration.name,
            ", ".join(refused),
            type(serializable).__name__,
        )
        # dropping only the refused key would write an entry the component
        # never asked for: a renamed setting would lose its new key and keep
        # the old one
        return None

    def _register_framework_values(
        self, registry: Registry, devices: Callable[[], DeviceMapping]
    ) -> None:
        """Register everything the framework knows on *registry*.

        Every component may ask for it by type. The callback catalogue is a
        copy, complete because it is read in `setup`, once every router exists.
        """
        registry.register(SessionConfig, lambda: self._session_config, owner=SESSION)
        registry.register(DeviceMapping, devices, owner=SESSION)
        registry.register(
            SessionPathProvider, lambda: self._path_provider, owner=SESSION
        )
        if self._catalog is not None:
            address = CatalogAddress(self._catalog.uri)
            registry.register(CatalogAddress, lambda: address, owner=SESSION)
        registry.register(CallbackCatalogue, self._catalogue, owner=SESSION)

    def _claim(self, registry: Registry, declaration: Declaration) -> None:
        """Register every key *declaration* fills, before anything is built.

        Registering them all first lets the registry compile its graph once.
        A key answers `None` until `_construct` fills it.
        """
        registry.register(
            declaration.key, self._built_reader(declaration.key), owner=declaration.name
        )
        shared = claim_shared(declaration.cls, declaration.name, self._shared)
        if (
            self._class_counts[declaration.cls] == 1
            # a component sharing its own class registers it as shared, once
            and declaration.cls not in shared.values()
        ):
            registry.register(
                declaration.cls,
                self._built_reader(declaration.cls),
                owner=declaration.name,
            )
        for key in shared.values():
            registry.register(key, self._built_reader(key), owner=declaration.name)

    def _built_reader(self, key: object) -> Callable[[], object]:
        return lambda: self._filled.get(key)

    def _catalogue(self) -> dict[str, CallbackType]:
        """Return the document routers in declaration order."""
        return {
            n: self._callbacks[n] for n in self._declarations if n in self._callbacks
        }

    def _set_configuration(self, config: SessionFile, name: str) -> None:
        """Set the session configuration, for the components to read.

        *name* is what the session is called when the configuration does not
        say, which the session takes from its own class.
        """
        self._session_config = SessionConfig(
            schema_version=config.schema_version,
            frontend=frontend_of(type(self)),
            session=name if config.session is None else config.session,
            mock=config.mock,
            metadata=dict(config.metadata),
        )

    @property
    def callbacks(self) -> dict[str, CallbackType]:
        """The document routers the session built, by name."""
        return dict(self._callbacks)

    def _set_components(self, components: Mapping[str, object]) -> None:
        """Record the names built components are known by.

        Both mappings are filled in place rather than rebound.
        """
        # a live view handed to a component during the build holds this
        # mapping itself; rebinding would leave it with the empty one
        self._built_components.clear()
        self._built_components.update(components)
        self._names.clear()
        self._names.update({id(c): name for name, c in components.items()})

    @property
    def connections(self) -> list[Connection]:
        """The links established so far."""
        return list(self._wiring.connections)

    @property
    def unconnected(self) -> Unconnected:
        """Ports of the built components that no connection reaches.

        The complement of `connections`: what a component
        offers and nothing uses.

        Raises
        ------
        WiringError
            If a component exposes two signals under one port name.
        """
        return self._wiring.unconnected()

    def satisfying(self, protocol: TypeForm[P]) -> dict[str, P]:
        """Return the built components satisfying *protocol*, by name."""
        return satisfying(self._built_components, protocol)

    def rejected(self, protocol: type) -> dict[str, list[str]]:
        """Return why each component that nearly satisfies *protocol* does not."""
        return rejected(self._built_components, protocol)

    def disconnect_all(self) -> None:
        """Undo every connection and subscription made through this session."""
        self._wiring.undo()

    def _view_declarations(self) -> list[Declaration]:
        """Return the declarations of the views, built or not, in the order they are declared."""
        return [d for d in self._declarations.values() if d.kind is Layer.VIEW]

    def _components(self) -> list[Declaration]:
        return [
            d
            for d in self._declarations.values()
            if d.kind is not Layer.DEVICE and d.refusal is None
        ]

    def build_presenters(self) -> None:
        """Construct the presenter layer, in the order it depends in."""
        self._construct(Layer.PRESENTER)

    def build_views(self) -> None:
        """Construct the view layer, in the order it depends in."""
        self._construct(Layer.VIEW)

    def setup_components(self) -> None:
        """Hand every component what another component owns.

        Every presenter and view exists by now, so a `setup` may take a value
        another component shares, a census of the session, or a component
        itself. One that cannot run is reported and changes nothing else: the
        component keeps its place, its wiring and what its constructor made,
        and what its `setup` was going to assign is missing where it is used.

        Raises
        ------
        RuntimeError
            If the registry step has not opened the registry yet.
        TypeError
            If a `setup` asks for something nothing in the session declares.
        """
        registry = self._require_registry()
        components = self._components()
        built = {d.name: d.instance for d in components if d.instance is not None}
        for declaration in components:
            if declaration.instance is None or not issubclass(
                declaration.cls, HasSetup
            ):
                continue
            reason = self._call_setup(declaration, registry, built)
            if reason is not None:
                self._not_set_up[declaration.name] = reason
                logger.warning(
                    "Failed to set up %s '%s': %s",
                    declaration.kind,
                    declaration.name,
                    reason,
                )
        self._require_compute().start(built)

    def _require_compute(self) -> SessionCompute:
        """Return the pools the registry step set up.

        Raises
        ------
        RuntimeError
            If the registry step has not run yet.
        """
        if self._compute is None:
            raise RuntimeError(
                "The registry step has to run before a component is built or set up"
            )
        return self._compute

    def _require_registry(self) -> Registry:
        """Return the registry the registry step opened.

        Raises
        ------
        RuntimeError
            If the registry step has not run yet.
        """
        if self._registry is None:
            raise RuntimeError(
                "The registry step has to run before a component is built or set up"
            )
        return self._registry

    def _call_setup(
        self,
        declaration: Declaration,
        registry: Registry,
        built: Mapping[str, object],
    ) -> BaseException | None:
        """Run the `setup` of the component *declaration* built, and return why it could not run, if so.

        Raises
        ------
        TypeError
            If the `setup` asks for something nothing in the session declares.
        """
        # `as_protocol` cannot take the generic `HasSetup`, which mypy
        # refuses as a type form; the caller checked the class
        ready = cast("HasSetup[...]", declaration.instance)
        refusal = asks_for_pool(f"{declaration.name}.setup", ready.setup)
        if refusal is not None:
            return refusal
        compute = self._require_compute()
        executors: dict[str, object] = {
            pname: compute.executor(kind, declaration.name, self.on_release)
            for pname, kind in executor_params(ready.setup).items()
        }
        params = get_setup_params(declaration.cls)
        questions = {
            pname: shape
            for pname, hint in params.items()
            if pname not in executors and (shape := shape_of(hint)) is not None
        }
        reason = self._not_built(
            registry,
            f"{declaration.name}.setup",
            {
                p: h
                for p, h in params.items()
                if p not in questions and p not in executors
            },
        )
        if reason is not None:
            return reason
        try:
            answers = {
                **executors,
                **self._answers_for(declaration, questions, built),
            }
        except NoAnswer as e:
            return TypeError(str(e))
        try:
            registry.call(setup_call(ready, declaration.name, answers))
        except Exception as e:  # noqa: BLE001 - a setup must not abort the app
            return e
        return None

    def _answers_for(
        self,
        declaration: Declaration,
        questions: Mapping[str, tuple[Shape, type]],
        built: Mapping[str, object],
    ) -> dict[str, object]:
        """Answer the protocol questions *declaration*'s `setup` asks.

        A census reads the components; one answer may also be a value a
        component shares. A single answer from a later layer is refused, as a
        value from one is.

        Raises
        ------
        NoAnswer
            Naming the components that failed to build, when exactly one
            answer was demanded and only they could have given it.
        TypeError
            If several objects answer where one was asked for, none does and
            nothing that failed would have, or the answer comes from a later
            layer.
        """
        answers: dict[str, object] = {}
        for pname, (shape, protocol) in questions.items():
            where = f"{declaration.name!r} in its {pname!r} parameter"
            try:
                value, owners = answer(
                    shape, protocol, declaration.name, built, self._shared_values, where
                )
            except NoAnswer as e:
                failed = [
                    d.name
                    for d in self._declarations.values()
                    if d.name in self._failed and _structural.satisfies(d.cls, protocol)
                ]
                if not failed:
                    raise TypeError(str(e) + near_misses(built, protocol)) from None
                raise NoAnswer(f"{listed(failed)} was not built") from None
            if shape != "every":
                for owner in owners:
                    target = self._declarations.get(owner)
                    if target is not None:
                        refuse_backwards(
                            declaration, target, f"its {pname!r} parameter"
                        )
            self._answered.update(owners)
            answers[pname] = value
        return answers

    def _construct(self, layer: Layer) -> None:
        """Build every component of *layer* and fill the keys it was registered under.

        The registry step registered each component under its own key, under
        its class when no other declaration names that class, and under every
        type it shares; building it fills those keys, so a collaborator may ask
        for it either way.

        The order is the order the layer declares them in: a component takes
        nothing another component owns, so nothing has to be built first. One
        that cannot be built is logged and skipped, so that a session missing a
        part of itself still comes up.

        Raises
        ------
        RuntimeError
            If the registry step has not opened the registry yet.
        """
        registry = self._require_registry()
        compute = self._require_compute()
        declarations = [d for d in self._components() if d.kind is layer]
        view_arguments = self.view_arguments if layer is Layer.VIEW else {}
        for declaration in declarations:
            refusal = asks_for_pool(declaration.name, declaration.cls)
            if refusal is not None:
                self._skip(declaration, refusal)
                continue
            # made before the component, so its own teardown is released first,
            # the executors of its setup included
            executors = {
                kind: compute.executor(kind, declaration.name, self.on_release)
                for kind in component_kinds(declaration.cls)
            }
            passed = {
                **view_arguments,
                **{
                    pname: satisfying(self._device_index, protocol)
                    for pname, protocol in device_questions(
                        declaration.cls, declaration.cfg_kwargs
                    ).items()
                },
                **{
                    pname: executors[kind]
                    for pname, kind in executor_params(declaration.cls).items()
                },
            }
            params = injectable(declaration.cls, declaration.cfg_kwargs, passed=passed)
            reason = self._not_built(registry, declaration.name, params)
            if reason is not None:
                self._skip(declaration, reason)
                continue
            try:
                instance = registry.call(factory(declaration, self._on_built, passed))
            except Exception as e:  # noqa: BLE001 - a missing component must not abort the app
                self._skip(declaration, e)
                continue
            keys = shared_keys(declaration.cls)
            self._filled[declaration.key] = instance
            if (
                self._class_counts[declaration.cls] == 1
                and declaration.cls not in keys.values()
            ):
                self._filled[declaration.cls] = instance
            shared = read_shared(instance, keys)
            self._filled.update(zip(keys.values(), shared, strict=True))
            self._shared_values.extend((declaration.name, value) for value in shared)
            if isinstance(instance, DocumentRouter):
                self._callbacks[declaration.name] = instance

    def _not_built(
        self, registry: Registry, name: str, params: Mapping[str, Any]
    ) -> TypeError | None:
        """Return why *name* goes without a collaborator, `None` when it has all.

        A parameter left unanswered by a component this build already failed
        on is a consequence of that failure, and the reason names the
        components. One nothing ever declared is a mistake in the session and
        raises. One declared whose value is `None` is left to the call, which
        refuses it by name.

        Raises
        ------
        TypeError
            Naming the parameters and the types nothing answers.
        """
        missing = unanswered(registry, params)
        if not missing:
            return None
        absent = self._blamed(hint for _, hint in missing)
        if absent:
            return TypeError(f"{listed(sorted(absent))} was not built")
        undeclared = [
            (pname, hint)
            for pname, hint in missing
            if next(registry.providers(hint), None) is None
        ]
        if undeclared:
            raise TypeError(unanswered_message(name, undeclared))
        return None

    def _blamed(self, hints: Iterable[object]) -> set[str]:
        """Return the names of failed components that would have answered *hints*.

        A component registers itself under its key and, when it is the only
        declaration naming its class, under that class too, and it registers
        every type it shares, so those are the ways a collaborator can have
        asked for it.
        """
        wanted = set(hints)
        return {
            declaration.name
            for declaration in self._declarations.values()
            if declaration.name in self._failed
            and (
                declaration.key in wanted
                or (
                    declaration.cls in wanted
                    and self._class_counts[declaration.cls] == 1
                )
                or wanted & set(shared_keys(declaration.cls).values())
            )
        }

    def _skip(self, declaration: Declaration, reason: BaseException) -> None:
        """Record and report a component the session is going on without."""
        self._failed[declaration.name] = reason
        logger.error(
            "Failed to build %s '%s': %s", declaration.kind, declaration.name, reason
        )

    def _check_layers(self, declarations: list[Declaration]) -> None:
        """Refuse a component whose `setup` reaches into a later layer.

        The refusal holds although every component exists when `setup` runs:
        a presenter's `setup` cannot take a view.

        Raises
        ------
        TypeError
            If a component takes a value a later layer owns.
        """
        by_type = owners(declarations, self._class_counts)
        routers = [d for d in declarations if issubclass(d.cls, DocumentRouter)]
        for declaration in declarations:
            if not issubclass(declaration.cls, HasSetup):
                continue
            for pname, hint in get_setup_params(declaration.cls).items():
                wanted = without_none(hint)
                where = f"its {pname!r} parameter"
                if wanted == CallbackCatalogue:
                    for router in routers:
                        refuse_backwards(declaration, router, where)
                target = by_type.get(wanted)
                if target is None:
                    continue
                refuse_backwards(declaration, target, where)

    def _refuse_component_values(self, declarations: list[Declaration]) -> None:
        """Refuse a constructor taking something another component owns.

        A component is constructed before its peers, so only `setup` can be
        given a component, its class, or a type another component shares.

        Raises
        ------
        TypeError
            Naming the parameter and the component that owns what it asks for.
        """
        by_type = owners(declarations, self._class_counts)
        by_type.update({d.key: d for d in declarations})
        for declaration in declarations:
            for pname, hint in injectable(
                declaration.cls, declaration.cfg_kwargs
            ).items():
                wanted = without_none(hint)
                target = by_type.get(wanted)
                if wanted == CallbackCatalogue:
                    raise TypeError(
                        f"{declaration.name!r} takes the callback catalogue in "
                        f"its {pname!r} parameter, which no component exists to "
                        "fill yet; ask for it in 'setup'."
                    )
                if target is not None:
                    raise TypeError(
                        f"{declaration.name!r} takes {target.name!r} in its "
                        f"{pname!r} parameter, and a component is constructed "
                        "before its peers; ask for it in 'setup'."
                    )

    @overload
    def _built(self, layer: Literal[Layer.PRESENTER]) -> dict[str, NamedComponent]: ...
    @overload
    def _built(self, layer: Literal[Layer.VIEW]) -> dict[str, AttachableComponent]: ...
    def _built(self, layer: Layer) -> dict[str, Any]:
        return {
            d.name: d.instance
            for d in self._declarations.values()
            if d.kind is layer and d.instance is not None
        }

    def _verify(self, declaration: Declaration, instance: object) -> None:
        """Check a component just built against the protocol of its layer.

        Raises
        ------
        TypeError
            If the instance does not satisfy its layer's protocol.
        """
        protocol: type = (
            AttachableComponent if declaration.kind is Layer.VIEW else NamedComponent
        )
        reasons = _structural.problems(instance, protocol)
        if reasons:
            raise TypeError(
                f"{declaration.name!r} is declared as a {declaration.kind}, but "
                f"does not satisfy {protocol.__name__!r}: " + "; ".join(reasons)
            )

    def start_services(self) -> None:
        """Start the launched services together, and attach to the rest.

        The step takes as long as the slowest service. A service that does not
        start is logged, and devices naming it are skipped. An interrupt, such
        as a stop request, waits for the starts under way and stops every
        service they launched before it leaves the step. Each stop is a
        release, so `shutdown` stops services after every component, the last
        declared first. Before that it closes what the transport holds open
        to them, so no connection is cut under it and a rebuilt session
        reconnects at once.

        A session whose configuration sets `mock` starts none: its devices
        connect to simulated backends, which reach no service.
        """
        self._failed_services = {}
        self._start_catalog()
        if not self._services:
            return
        if self._configuration().mock:
            logger.info("Services not started: the session is mocked")
            return
        pool = ThreadPoolExecutor(len(self._services), "service-start")
        try:
            starts = {
                name: pool.submit(service.start)
                for name, service in self._services.items()
            }
            pool.shutdown()
        except BaseException:
            # a start still running would launch its process after a stop made now
            pool.shutdown(cancel_futures=True)
            for service in self._services.values():
                service.stop()
            raise
        for name, start in starts.items():
            error = start.exception()
            if error is not None:
                self._failed_services[name] = error
                logger.error("Failed to start service '%s': %s", name, error)
            elif self._services[name].launched:
                self.on_release(self._services[name].stop)
        # releases run last first, so the channels close before any service stops
        self.on_release(lambda: run_coro(TRANSPORTS[self._transport].release()))
        launched = sum(service.launched for service in self._services.values())
        attached = len(self._services) - launched
        started = launched - len(self._failed_services)
        counts = [f"started: {started}/{launched}"] if launched else []
        counts += [f"attached: {attached}"] if attached else []
        summary = f"Services {', '.join(counts)}"
        failed = ", ".join(f"{n} ({e})" for n, e in self._failed_services.items())
        if failed:
            logger.warning("%s\nNot started: %s", summary, failed)
        else:
            logger.info(summary)

    def _start_catalog(self) -> None:
        """Start the catalog the storage section asks for, or log why it could not.

        It is stopped after every component and service, being released first.
        """
        catalog = self.storage.catalog
        if catalog is None:
            return
        try:
            self._catalog = start_catalog(catalog, self.path_provider)
        except Exception as e:  # noqa: BLE001 - a catalog that fails must not abort the app
            logger.error("Failed to start the catalog: %s", e)
            return
        self.on_release(self._close_catalog)

    def _close_catalog(self) -> None:
        """Stop the session's catalog."""
        if self._catalog is not None:
            self._catalog.close()
            self._catalog = None

    def build_devices(self) -> None:
        """Construct the devices, which are built from no other component.

        They are built before the registry opens, each from its own declaration
        alone. Each keyword a device maps to a service receives that service's
        prefix. A keyword whose service did not start is left out when its
        default is `None`, so the device builds without that piece; otherwise
        the device is skipped, as it is when the service is not declared or
        gives no prefix.
        """
        for declaration in self._declarations.values():
            if declaration.kind is not Layer.DEVICE or declaration.refusal is not None:
                continue
            try:
                prefixes = self._prefixes_for(declaration)
                device = declaration.cls(
                    name=declaration.name,
                    **declaration.cfg_kwargs,
                    **prefixes,
                    **self._path_provider_for(declaration),
                )
            except Exception as e:  # noqa: BLE001 - a missing device must not abort the app
                self._failed[declaration.name] = e
                logger.error("Failed to build device '%s': %s", declaration.name, e)
                continue
            self._devices[declaration.name] = device
            self._keep(declaration, device)
            left_out = {
                k: s for k, s in declaration.services.items() if k not in prefixes
            }
            if left_out:
                self._built_without[declaration.name] = left_out
            # a device the session connects is given back only once it has
            # connected: one that did not has nothing to give back
            if not declaration.autoconnect:
                self._register_teardown(device, declaration.name)

    def _prefixes_for(self, declaration: Declaration) -> dict[str, str]:
        """Return the prefix each keyword of *declaration* gets from its service.

        A keyword whose service did not start is left out when the device's
        default for it is `None`.

        Raises
        ------
        LookupError
            If the device names a service that is not declared.
        RuntimeError
            If the device names a service that did not start, for a keyword
            whose default is not `None`.
        ValueError
            If the device names a service that gives no prefix.
        """
        params = inspect.signature(declaration.cls).parameters
        prefixes = {}
        for keyword, name in declaration.services.items():
            service = self._services.get(name)
            if service is None:
                raise LookupError(f"service {name!r} is not declared")
            if name in self._failed_services:
                if keyword in params and params[keyword].default is None:
                    continue
                raise RuntimeError(f"service {name!r} was not started")
            if not service.prefix:
                raise ValueError(f"service {name!r} gives no prefix")
            prefixes[keyword] = service.prefix
        return prefixes

    def _path_provider_for(self, declaration: Declaration) -> dict[str, object]:
        """Return the `path_provider` keyword, for a device whose constructor takes it.

        Raises
        ------
        TypeError
            If the constructor takes `path_provider` by position only, where
            the session, passing it by keyword, cannot reach it.
        """
        parameter = inspect.signature(declaration.cls).parameters.get("path_provider")
        if parameter is None or parameter.kind is inspect.Parameter.VAR_POSITIONAL:
            return {}
        if parameter.kind is inspect.Parameter.POSITIONAL_ONLY:
            raise TypeError(
                f"{declaration.cls.__name__} takes 'path_provider' by position "
                "only; the session passes it by keyword"
            )
        return {"path_provider": self.path_provider}

    def connect_built_devices(self) -> None:
        """Connect every autoconnect device at once.

        To a simulated backend when the configuration sets `mock`, to what
        the device names otherwise. A device not connected within 10 seconds
        (`CONNECT_TIMEOUT`) is dropped and recorded as failed, like one that
        fails to build, and its `shutdown` is never called. One that
        connected has its `shutdown` registered as a release.
        """
        mock = self._configuration().mock
        targets = {
            name: device
            for name, device in self._devices.items()
            if self._declarations[name].autoconnect
        }
        if not targets:
            return

        async def connect_all() -> list[BaseException | None]:
            return await asyncio.gather(
                *(
                    device.connect(mock=mock, timeout=CONNECT_TIMEOUT)
                    for device in targets.values()
                ),
                return_exceptions=True,
            )

        for name, result in zip(targets, run_coro(connect_all()), strict=True):
            if result is None:
                self._register_teardown(targets[name], name)
                continue
            declaration = self._declarations[name]
            reason = self._connection_failure(declaration, result)
            self._failed[name] = ConnectionError(reason)
            del self._devices[name]
            self._built_without.pop(name, None)
            declaration.instance = None
            for attribute in self._held_as(declaration):
                delattr(self, attribute)
            logger.error("Failed to connect device '%s': %s", name, reason)

    def _connection_failure(
        self, declaration: Declaration, error: BaseException
    ) -> str:
        """Return why *declaration*'s device did not connect, naming its service."""
        # ophyd-async pads the message of a NotConnectedError with whitespace
        detail = str(error).strip()
        services = [
            f"{s.name!r} ({'launched' if s.launched else 'attached'})"
            for name in dict.fromkeys(declaration.services.values())
            if name not in self._failed_services
            and (s := self._services.get(name)) is not None
        ]
        match services:
            case []:
                return detail
            case [service]:
                which = f"service {service}"
            case _:
                which = f"one of services {', '.join(services)}"
        return f"{which} did not answer within {CONNECT_TIMEOUT:g} s: {detail}"

    def _on_built(self, declaration: Declaration, instance: NamedComponent) -> None:
        self._verify(declaration, instance)
        self._keep(declaration, instance)
        self._register_teardown(instance, declaration.name)

    def _keep(
        self, declaration: Declaration, instance: Device | NamedComponent
    ) -> None:
        """Hold *instance* as what *declaration* built."""
        declaration.instance = instance
        for attribute in self._held_as(declaration):
            setattr(self, attribute, instance)

    def _held_as(self, declaration: Declaration) -> tuple[str, ...]:
        """Return the attributes of the session that hold what *declaration* builds.

        Its name, and the attribute it was declared under where the two differ
        and the session does not answer that attribute itself. A half of a
        stack is held by the stack's attribute alone, so it has none.
        """
        if any(declaration.name in stack.roles for stack in self._stacks.values()):
            return ()
        if declaration.attribute == declaration.name or hasattr(
            type(self), declaration.attribute
        ):
            return (declaration.name,)
        return (declaration.name, declaration.attribute)

    def _register_teardown(self, component: object, name: str) -> None:
        """Hand the session's own teardown to the one owner of it.

        A component that declares `shutdown` is finalized without having to
        ask for it; one that does not needs no teardown at all.
        """
        if isinstance(component, HasShutdown):
            self.on_release(shutdown_call(component, name))

    def _shut_down_hook(self, hook: HasShutdown) -> None:
        """Shut *hook* down, unless it failed at a hook point and was skipped."""
        if not self._was_skipped(hook):
            shutdown_call(hook, type(hook).__name__)()

    def _warn_unused(self) -> None:
        """Report a component and a shared value the session never uses.

        Neither stops the build. Runs after the wiring, the last step that can
        put a component to use.
        """
        declarations = [d for d in self._components() if d.instance is not None]
        asked = {
            d.name: [without_none(hint) for hint in self._asked_for(d)]
            for d in declarations
        }
        wanted = {hint for hints in asked.values() for hint in hints}
        by_type: dict[Any, Declaration] = {
            d.cls: d for d in declarations if self._class_counts[d.cls] == 1
        }
        by_type.update({d.key: d for d in declarations})
        used = self._used(declarations, wanted)
        for declaration in declarations:
            provided = shared_keys(declaration.cls)
            for method, key in provided.items():
                if key not in wanted:
                    logger.debug(
                        "%s.%s shares %r, which no component asks for",
                        declaration.name,
                        method,
                        getattr(key, "__name__", key),
                    )
            self._warn_double_route(declaration, asked[declaration.name], by_type)
            if (
                not provided
                and not asked[declaration.name]
                and declaration.name not in used
            ):
                logger.warning(
                    "%r shares nothing, asks for nothing and is wired to nothing; "
                    "it is built and reachable, and does nothing",
                    declaration.name,
                )

    def _warn_interchangeable(self) -> None:
        """Report two protocols asked for that the same components satisfy."""
        protocols = {
            shape[1]
            for declaration in self._components()
            for hint in self._asked_for(declaration)
            if (shape := shape_of(hint)) is not None
        }
        for first, second in combinations(
            sorted(protocols, key=lambda p: p.__qualname__), 2
        ):
            if _structural.interchangeable(first, second):
                logger.warning(
                    "%r and %r have the same members, so every component "
                    "satisfying one satisfies the other; give each a member of "
                    "its own",
                    first.__qualname__,
                    second.__qualname__,
                )

    def _asked_for(self, declaration: Declaration) -> list[Any]:
        """Return every type *declaration* asks for, constructor and `setup`."""
        return [
            *injectable(declaration.cls, declaration.cfg_kwargs).values(),
            *device_questions(declaration.cls, declaration.cfg_kwargs).values(),
            *(
                get_setup_params(declaration.cls).values()
                if issubclass(declaration.cls, HasSetup)
                else ()
            ),
        ]

    def _warn_double_route(
        self,
        declaration: Declaration,
        asked: list[Any],
        by_type: Mapping[Any, Declaration],
    ) -> None:
        """Report a component that both holds another and publishes to it.

        Two routes to one component means an action written both ways runs
        twice. Which method a component calls is not knowable here, so a pair
        using each route for something different is named once and legally.

        Parameters
        ----------
        asked
            Every type *declaration* asks for.
        by_type
            The components, by their key and by a class no other declares.
            Holding a value a component shares is not holding the component.
        """
        held = {by_type[hint].name for hint in asked if hint in by_type}
        for connection in self._wiring.connections:
            if connection.publisher == declaration.name and connection.consumer in held:
                logger.warning(
                    "%r holds %r and is also connected to it; a bundle reaches a "
                    "component one way, by calling it or by a signal",
                    declaration.name,
                    connection.consumer,
                )

    def _used(self, declarations: list[Declaration], wanted: set[Any]) -> set[str]:
        """Check the components something in the session reaches.

        *wanted* is every type a constructor asks for, so a component another
        one is built from counts, by its key or by its class, and a router
        counts when something asks for the callback catalogue.
        """
        names = {c.publisher for c in self._wiring.connections}
        if CallbackCatalogue in wanted:
            names |= {d.name for d in declarations if issubclass(d.cls, DocumentRouter)}
        names |= {c.consumer for c in self._wiring.connections}
        names |= self._answered
        names |= {
            declaration.name
            for declaration in declarations
            if declaration.key in wanted or declaration.cls in wanted
        }
        return names


def unanswered(
    registry: Registry, params: Mapping[str, Any]
) -> list[tuple[str, object]]:
    """Return the parameters of *params* nothing in the registry answers.

    Everything a component may be built from is registered by the time it is
    reached, so a parameter with no provider has none coming.
    """
    return [
        (pname, hint)
        for pname, hint in params.items()
        if not is_optional(hint) and not held(registry, hint)
    ]


def held(registry: Registry, hint: object) -> bool:
    """Return whether *registry* has a value for *hint*, not only a key."""
    provider = next(registry.providers(hint), None)
    return provider is not None and provider() is not None


def unanswered_message(name: str, missing: list[tuple[str, object]]) -> str:
    """Return the refusal naming what *name* asked for and did not get."""
    named = listed(
        [f"{pname!r} ({getattr(hint, '__name__', hint)})" for pname, hint in missing],
        quote=False,
    )
    return (
        f"{name!r} asks for {named}, which nothing in the session provides. "
        "A component names the values it needs, and the session is not one of "
        "them."
    )


def refuse_unanswered(registry: Registry, name: str, params: Mapping[str, Any]) -> None:
    """Refuse *name* asking for something the session does not hold.

    Raises
    ------
    TypeError
        Naming the parameters and the types nothing answers.
    """
    missing = unanswered(registry, params)
    if missing:
        raise TypeError(unanswered_message(name, missing))


def owners(
    declarations: list[Declaration], counts: Mapping[type, int]
) -> dict[Any, Declaration]:
    """Return every type naming a component, by the declaration answering it.

    A class *counts* finds declared twice is left out: nothing can be injected
    by it, so no edge can name it.
    """
    found: dict[Any, Declaration] = {}
    for declaration in declarations:
        if counts[declaration.cls] == 1:
            found[declaration.cls] = declaration
        for provided in shared_keys(declaration.cls).values():
            found[provided] = declaration
    return found


def refuse_backwards(
    asker: Declaration,
    target: Declaration,
    where: str,
) -> None:
    """Refuse *asker* taking *target*, when *target* is in a later layer."""
    if ORDER[target.kind] <= ORDER[asker.kind]:
        return
    raise TypeError(
        f"{asker.name!r} is a {asker.kind} and {where} asks for "
        f"{target.name!r}, which is a {target.kind}. A {asker.kind} knows "
        f"nothing about a {target.kind}; share the value the other way, or "
        "move what they both need into an earlier layer."
    )


def as_protocol(instance: object, protocol: TypeForm[P]) -> P | None:
    """Return *instance* typed as the runtime-checkable *protocol*, or `None`."""
    # a value rather than a TypeIs keeps narrowing out of the caller, where
    # mypy reports a union of a class and a protocol checked against another
    # protocol as unreachable; the protocols passed are classes at runtime
    return cast("P", instance) if isinstance(instance, cast("type", protocol)) else None


def shortcut_report(lines: Iterable[str]) -> str:
    """Return *lines* under a "Keyboard shortcuts:" heading, one indented line each."""
    return "Keyboard shortcuts:\n" + "\n".join(f"  {line}" for line in lines)


def listed(names: Iterable[str], *, quote: bool = True) -> str:
    """Return *names* as an English list, empty reading as "nothing".

    Quoted unless the caller has already formatted each item.
    """
    items = [repr(name) for name in names] if quote else list(names)
    if len(items) < 2:
        return items[0] if items else "nothing"
    return f"{', '.join(items[:-1])} and {items[-1]}"


def near_misses(components: Mapping[str, object], protocol: type) -> str:
    """Report the components that carry some of *protocol*, and why not all."""
    return "".join(
        f"\n  {name!r}: " + "; ".join(reasons)
        for name, reasons in rejected(components, protocol).items()
    )


def frontend_of(cls: type) -> str | None:
    """Return the registered name of the frontend *cls* builds on, `None` for none.

    Only a frontend whose module is already imported is looked at: a class
    built on it has imported it, so nothing else needs loading.
    """
    nearest: tuple[int, str] | None = None
    for name, entry in frontends().items():
        module = sys.modules.get(entry.module)
        registered = getattr(module, entry.attr, None)
        if isinstance(registered, type) and registered in cls.__mro__:
            depth = cls.__mro__.index(registered)
            if nearest is None or depth < nearest[0]:
                nearest = (depth, name)
    return None if nearest is None else nearest[1]


def base_for(cls: type[Session], frontend: object) -> type[Session]:
    """Return the class a session naming *frontend* is built on.

    A session class already built against that toolkit is kept, so a subclass
    carrying its own declarations stays the one instantiated.
    """
    if frontend is None:
        return cls
    registered = frontends()
    entry = registered.get(str(frontend))
    if entry is None:
        raise ValueError(
            f"the configuration names frontend {frontend!r}, which no session "
            f"is built against. Known: {', '.join(sorted(registered))}."
        )
    try:
        resolved: type[Session] = entry.load()
    except ImportError as e:
        raise ImportError(
            f"the configuration names frontend {frontend!r}, which cannot be "
            f"imported: {e}. Install the packages it needs; the 'qt' frontend "
            "comes with the 'pyqt' and the 'pyside' extra, the 'fastapi' "
            "frontend with the 'fastapi' extra: `redsun[fastapi]`."
        ) from e
    if issubclass(cls, resolved):
        return cls
    if cls is not Session:
        raise TypeError(
            f"the configuration names frontend {frontend!r}, which builds on "
            f"{resolved.__name__}, but from_config was called on "
            f"{cls.__name__}, which is not one of those."
        )
    return resolved


def as_keys(given: str | Sequence[str] | None) -> tuple[str, ...]:
    """Return the keys a session file gives a command: none, one, or a list."""
    if given is None:
        return ()
    return (given,) if isinstance(given, str) else tuple(given)


def logged(release: Callable[[], None]) -> Callable[[], None]:
    """Return *release*, logging what it raises before the error leaves it."""

    def run() -> None:
        try:
            release()
        except Exception:
            logger.exception("A release raised while the session shut down")
            raise

    return run


def shutdown_call(component: HasShutdown, name: str) -> Callable[[], None]:
    """Return a plain call shutting *component* down, whether its `shutdown` is a coroutine or not.

    *name* is how a warning names *component*.
    """
    shutdown = component.shutdown
    # both protocols name one method, so only the function says which it is
    if not inspect.iscoroutinefunction(shutdown):
        return shutdown
    async_shutdown = cast("HasAsyncShutdown", component).shutdown
    return partial(await_shutdown, name, async_shutdown)


def await_shutdown(name: str, shutdown: Callable[[], Awaitable[None]]) -> None:
    """Run *shutdown* on the shared loop, cancelling and logging it after `SHUTDOWN_TIMEOUT` seconds."""
    try:
        run_coro(shutdown(), timeout=SHUTDOWN_TIMEOUT)
    except TimeoutError:
        logger.warning(
            "%s did not shut down within %g s; cancelled it", name, SHUTDOWN_TIMEOUT
        )


def provider_from_class(declaration: HookDeclaration, owner: str) -> object:
    """Construct the provider *declaration* names.

    Raises
    ------
    HookError
        If the class rejects the keys given.
    """
    named = ", ".join(repr(moment) for moment in declaration.moments)
    try:
        return declaration.cls(**declaration.kwargs)
    except Exception as e:
        raise HookError(
            f"cannot construct hook provider {declaration.cls.__name__!r} "
            f"declared on {owner} at {named} with "
            f"{sorted(declaration.kwargs)}: {e}"
        ) from e
