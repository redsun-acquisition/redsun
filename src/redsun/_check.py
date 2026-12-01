"""Check a session file without building it."""

from __future__ import annotations

import logging
from contextlib import suppress
from itertools import chain
from typing import TYPE_CHECKING, Literal

import yaml
from pydantic import PydanticUserError, ValidationError
from pydantic_core import to_json

from redsun import __version__
from redsun.errors import ConfigurationError, PluginError
from redsun.path_provider import PATH_PROVIDER_PORT, SessionPathProvider

from ._config import label
from ._describe import ENTRY_MODELS, entry_model
from ._hooks import distinct
from ._manifest import survey
from ._reports import FORMAT, SKIPPED, CheckReport, Component, Lookup, Problem
from ._structural import without_none
from .injection._provides import shared_keys
from .ports._wiring import class_ports
from .session._base import HELD, Session, unaccepted, unanswered_message
from .session._declarations import Layer
from .session._factories import parameters_of
from .session._layout import resolved_layout
from .session._plugins import load_providers, manifest, resolve

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator, Mapping, Sequence

    from ._config import SessionFile, Source
    from ._reports import Group, Status
    from .ports._wiring import PortNames
    from .session._declarations import Declaration

ORDER: dict[Status, int] = {"passed": 0, "undecided": 1, "failed": 2}
"""How bad each status is, so the worse of two ends decides a lookup."""


def check_report(files: Sequence[Source]) -> CheckReport:
    """Return what building *files* would find, found without building them.

    The `redsun` logger is raised above `ERROR` while the files are read, so
    the failures the report holds are not logged as well, and put back after.
    """
    logger = logging.getLogger("redsun")
    level = logger.level
    logger.setLevel(logging.CRITICAL)
    try:
        return checked(files)
    finally:
        logger.setLevel(level)


def checked(files: Sequence[Source]) -> CheckReport:
    """Read *files* as the build does, and record what it found."""
    problems = [
        Problem(kind="manifest", where=found.name, message=found.problem)
        for found in survey()
        if found.manifest is None
    ]
    where = ", ".join(label(source) for source in files)
    try:
        session = Session.from_config(list(files))
    # a YAMLError is neither: it is what parsing a file that is not YAML raises
    except (
        ImportError,
        OSError,
        PluginError,
        TypeError,
        ValueError,
        yaml.YAMLError,
    ) as e:
        return report([*problems, Problem(kind="session", where=where, message=str(e))])
    try:
        config = session._read()
    except ConfigurationError as e:
        return report([*problems, *value_problems(e)])
    # RuntimeError covers HookError and the missing packages of a catalog
    except (ImportError, RuntimeError, TypeError, ValueError) as e:
        return report([*problems, Problem(kind="session", where=where, message=str(e))])
    found, decided = constructor_findings(session, config)
    return report(
        [*problems, *found],
        components=list(components(session, config, decided)),
        lookups=[
            *layout_lookups(session),
            *wiring_lookups(session, config),
            *pair_lookups(session, config),
            *stack_lookups(session),
        ],
    )


def report(
    problems: list[Problem],
    *,
    components: list[Component] | None = None,
    lookups: list[Lookup] | None = None,
) -> CheckReport:
    """Return a report of *problems* and, when reading went through, its records."""
    return CheckReport(
        redsun=__version__,
        format=FORMAT,
        problems=problems,
        components=components or [],
        lookups=lookups or [],
        skipped=list(SKIPPED),
    )


def value_problems(error: ConfigurationError) -> list[Problem]:
    """Return one `value` problem for each line *error* lists."""
    problems = []
    for line in error.problems:
        where, _, message = line.partition(": ")
        problems.append(Problem(kind="value", where=where, message=message))
    return problems


def class_path(cls: type) -> str | None:
    """Return *cls* as `module:ClassName`, or `None` for the stand-in of a class not found."""
    return None if cls is object else f"{cls.__module__}:{cls.__qualname__}"


def component(
    name: str,
    group: Group,
    cls: type | None,
    entry: object,
    status: Status,
    reason: str | None = None,
) -> Component:
    """Return the record of one component, its plugin read from its file *entry*."""
    return Component.model_validate(
        {
            "name": name,
            "group": group,
            "plugin_name": getattr(entry, "plugin_name", None),
            "plugin_id": getattr(entry, "plugin_id", None),
            "class": None if cls is None else class_path(cls),
            "status": status,
            "reason": reason,
        }
    )


def components(
    session: Session,
    config: SessionFile,
    decided: Mapping[str, tuple[Status, str]],
) -> Iterator[Component]:
    """Yield a record for each component, stack, service and hook provider.

    A component the build's reading found nothing wrong with takes its
    status from *decided*, what its constructor keys say, when it is there.
    """
    stack_of = {
        half: stack.name for stack in session._stacks.values() for half in stack.roles
    }
    refused_stacks = config.stacks.keys() - session._stacks.keys()
    declarations = sorted(
        session._declarations.values(), key=lambda d: list(Layer).index(d.kind)
    )
    for declaration in declarations:
        # a stack that cannot be made declares its halves as stand-ins; it is
        # recorded once, under stacks, below
        if declaration.cls is object and any(
            declaration.name == name or declaration.name.startswith(f"{name}_")
            for name in refused_stacks
        ):
            continue
        group: Group = declaration.kind.section  # type: ignore[assignment]
        entry = getattr(config, group).get(declaration.source)
        if entry is None and declaration.name in stack_of:
            entry = config.stacks.get(stack_of[declaration.name])
        failure = session._failed.get(declaration.name)
        missing = [
            s for s in declaration.services.values() if s not in session._services
        ]
        if failure is None and missing:
            failure = LookupError(f"service {missing[0]!r} is not declared")
        if failure is None and declaration.refusal is None:
            refused = unaccepted(declaration.cls, declaration.cfg_kwargs)
            if refused:
                failure = TypeError(
                    f"its class takes no {', '.join(map(repr, refused))}"
                )
        status: Status = "passed" if failure is None else "failed"
        why = None if failure is None else str(failure)
        if failure is None and declaration.name in decided:
            status, why = decided[declaration.name]
        unfollowed = "; ".join(
            f"links no service for {keyword!r}; its plugin suggests service "
            f"{service_id!r}"
            for keyword, service_id in unfollowed_suggestions(
                declaration, entry
            ).items()
        )
        if unfollowed and status == "passed":
            status, why = "undecided", unfollowed
        elif unfollowed:
            why = unfollowed if why is None else f"{why}; {unfollowed}"
        yield component(declaration.name, group, declaration.cls, entry, status, why)
    for stack in session._stacks.values():
        yield component(
            stack.name, "stacks", stack.cls, config.stacks.get(stack.name), "passed"
        )
    for name in sorted(refused_stacks):
        reason = session._failed.get(name)
        yield component(
            name,
            "stacks",
            None,
            config.stacks[name],
            "failed",
            None if reason is None else str(reason),
        )
    for name in session._services:
        yield component(name, "services", None, config.services.get(name), "passed")
    for name, error in session._unresolved_services.items():
        yield component(
            name, "services", None, config.services.get(name), "failed", str(error)
        )
    for name, entry in config.providers.items():
        try:
            cls = resolve(entry.plugin_name, entry.plugin_id, "providers")
        except PluginError as e:
            yield component(name, "providers", None, entry, "failed", str(e))
            continue
        if cls is None:
            yield component(name, "providers", None, entry, "failed", "names no plugin")
        else:
            yield component(name, "providers", cls, entry, "passed")
    for provider in distinct(chain.from_iterable(session.hooks.values())):
        cls = type(provider)
        yield component(cls.__name__, "hooks", cls, None, "passed")
    for hook in session._failed_hooks:
        yield component(hook.name, "hooks", None, None, "failed", str(hook.reason))


def constructor_findings(
    session: Session, config: SessionFile
) -> tuple[list[Problem], dict[str, tuple[Status, str]]]:
    """Check the constructor keys of each device, presenter and view against its class.

    Returns a `value` problem for each value of the wrong type or outside its
    limits, and the status of each component its keys decide. A device
    missing a key, or asking for one no file can give, is `failed`. A
    presenter or view missing a key the session cannot fill stops the build,
    so it is `failed` with a `session` problem; one missing a key the session
    fills only if something provides its model type, or one a provider of
    the session shares, is `undecided`. Values are checked as the file can
    write them, so `"5"` is no number although `pydantic` would convert it. A
    component the build's reading already refused, or whose class cannot be
    described, is left out.
    """
    problems: list[Problem] = []
    decided: dict[str, tuple[Status, str]] = {}
    shared = shared_types(
        [*type(session).providers, *load_providers(config.providers).values()]
    )
    halves = {
        half: (stack.name, role)
        for stack in session._stacks.values()
        for half, role in stack.roles.items()
    }
    for declaration in session._declarations.values():
        section = declaration.kind.section
        if (
            section not in ENTRY_MODELS
            or declaration.cls is object
            or declaration.refusal is not None
            or declaration.name in session._failed
        ):
            continue
        device = section == "devices"
        try:
            parameters = parameters_of(declaration.cls, HELD, device=device)
            model = entry_model(declaration.cls, section, parameters)
        except (PydanticUserError, TypeError, ValueError):
            continue
        if parameters.refusal is not None:
            decided[declaration.name] = ("failed", parameters.refusal)
            continue
        try:
            # the build hands the file's values over unconverted
            model.model_validate_json(
                to_json(dict(declaration.cfg_kwargs)), strict=True
            )
            continue
        except ValidationError as error:
            errors = error.errors()
        path = entry_path(declaration, halves)
        providers = {
            filled.name: filled.type for filled in parameters.filled if filled.file
        }
        missing: list[str] = []
        undecided: list[str] = []
        for found in errors:
            key = ".".join(map(str, found["loc"]))
            # a field missing inside a given value is a wrong value, not a missing key
            if found["type"] != "missing" or len(found["loc"]) > 1:
                problems.append(
                    Problem(kind="value", where=f"{path}.{key}", message=found["msg"])
                )
            elif key in providers:
                undecided.append(
                    f"the session fills {key!r} only if something provides "
                    f"{providers[key]}, and the build stops otherwise"
                )
            elif key in declaration.services:
                continue
            elif not device and without_none(parameters.fields[key][0]) in shared:
                undecided.append(
                    f"the session fills {key!r} from a provider sharing "
                    f"{parameters.fields[key][0]}, if it gives a value"
                )
            else:
                missing.append(key)
        if missing and not device:
            hints = [(key, parameters.fields[key][0]) for key in missing]
            problems.append(
                Problem(
                    kind="session",
                    where=path,
                    message=unanswered_message(declaration.name, hints),
                )
            )
        if missing:
            reason = "; ".join(f"missing {key!r}" for key in missing)
            decided[declaration.name] = ("failed", reason)
        elif undecided:
            decided[declaration.name] = ("undecided", "; ".join(undecided))
    return problems, decided


def shared_types(providers: Iterable[type]) -> set[object]:
    """Return the types *providers* share through their `provides` methods.

    A provider whose shared types cannot be read is left out; the build
    refuses it on its own.
    """
    found: set[object] = set()
    for cls in providers:
        with suppress(NameError, TypeError):
            found.update(shared_keys(cls).values())
    return found


def unfollowed_suggestions(declaration: Declaration, entry: object) -> dict[str, str]:
    """Return the services a device's manifest suggests for keywords it leaves open.

    A keyword is open when the device links no service for it and its entry
    gives no value for it. Anything but a device from a plugin has none.
    """
    plugin_name = getattr(entry, "plugin_name", None)
    plugin_id = getattr(entry, "plugin_id", None)
    if declaration.kind is not Layer.DEVICE or plugin_name is None or plugin_id is None:
        return {}
    try:
        listed = manifest(plugin_name).devices.get(plugin_id)
    except PluginError:
        return {}
    if listed is None:
        return {}
    return {
        keyword: service_id
        for keyword, service_id in listed.suggestions().items()
        if keyword not in declaration.services and keyword not in declaration.cfg_kwargs
    }


def entry_path(declaration: Declaration, halves: Mapping[str, tuple[str, str]]) -> str:
    """Return the path of *declaration*'s entry in the session file.

    A stack half's keys sit under its stack and role, as `stacks.<stack>.<role>`;
    *halves* gives the stack and role of each half by its name.
    """
    if declaration.name in halves:
        stack, role = halves[declaration.name]
        return f"stacks.{stack}.{role}"
    return f"{declaration.kind.section}.{declaration.name}"


def layout_lookups(session: Session) -> Iterator[Lookup]:
    """Yield a failed lookup for each name the layout gives that no view answers to."""
    if session._window_layout is None:
        return
    placements = {
        d.name: d.placement
        for d in session._declarations.values()
        if d.kind is Layer.VIEW
    }
    _, dropped = resolved_layout(session._window_layout, placements, session.frontend)
    for name in dropped:
        reason = (
            f"view {name!r} would not be built"
            if name in placements and name in session._failed
            else "no declared view or stack has this name"
        )
        yield Lookup(section="layout", name=name, status="failed", reason=reason)


def component_class(session: Session, name: str) -> tuple[type | None, str | None]:
    """Return the class a wiring or pairing *name* reaches, or why it reaches none."""
    if name == PATH_PROVIDER_PORT:
        return SessionPathProvider, None
    declaration = session._declarations.get(name)
    if declaration is None or declaration.kind is Layer.DEVICE:
        return None, f"no presenter or view is declared as {name!r}"
    if name in session._failed:
        return None, f"{name!r} would not be built"
    return declaration.cls, None


def port_end(
    session: Session, path: str, kind: Literal["signal", "slot"]
) -> tuple[Status, str | None]:
    """Return whether the `component.port` *path* names a port of its class."""
    name, _, port = path.partition(".")
    if not name or not port or "." in port:
        return "failed", f"{path!r} is not a port path; expected 'component.port'"
    cls, reason = component_class(session, name)
    if cls is None:
        return "failed", reason
    names = class_ports(cls)
    found = names.signals if kind == "signal" else names.slots.keys()
    if port in found:
        return "passed", None
    listed = ", ".join(sorted(found)) or "none"
    return "undecided", f"{name!r} declares no {kind} {port!r}; its {kind}s: {listed}"


def worst(*ends: tuple[Status, str | None]) -> tuple[Status, str | None]:
    """Return the worse status of *ends*, with the reasons of the ends that are not passed."""
    status = max((status for status, _ in ends), key=ORDER.__getitem__)
    reasons = [reason for _, reason in ends if reason is not None]
    return status, "; ".join(reasons) or None


def wiring_lookups(session: Session, config: SessionFile) -> Iterator[Lookup]:
    """Yield a lookup for each link the `wiring` section names, one per target."""
    for source, targets in config.wiring.items():
        for target in [targets] if isinstance(targets, str) else targets:
            status, reason = worst(
                port_end(session, source, "signal"), port_end(session, target, "slot")
            )
            yield Lookup(
                section="wiring",
                name=f"{source} -> {target}",
                status=status,
                reason=reason,
            )


def reaches(sender: PortNames, receiver: PortNames) -> bool:
    """Return whether a signal of *sender* is named by a slot of *receiver*."""
    return any(sender.signals.intersection(names) for names in receiver.slots.values())


def paired(
    session: Session, section: Literal["pairs", "stacks"], first: str, second: str
) -> Lookup:
    """Return whether pairing *first* with *second* connects something, as their classes say."""
    name = f"{first} <-> {second}"
    (one, why_one), (other, why_other) = (
        component_class(session, first),
        component_class(session, second),
    )
    if one is None or other is None:
        reason = "; ".join(r for r in (why_one, why_other) if r is not None)
        return Lookup(section=section, name=name, status="failed", reason=reason)
    a, b = class_ports(one), class_ports(other)
    if reaches(a, b) or reaches(b, a):
        return Lookup(section=section, name=name, status="passed")
    return Lookup(
        section=section,
        name=name,
        status="undecided",
        reason="no slot of either class names a signal of the other",
    )


def pair_lookups(session: Session, config: SessionFile) -> Iterator[Lookup]:
    """Yield a lookup for each pair the `pairs` section names."""
    for first, second in config.pairs:
        yield paired(session, "pairs", first, second)


def stack_lookups(session: Session) -> Iterator[Lookup]:
    """Yield a lookup for the pairing of each stack's presenter with each of its views."""
    for stack in session._stacks.values():
        for view in stack.views.values():
            yield paired(session, "stacks", stack.presenter, view)
