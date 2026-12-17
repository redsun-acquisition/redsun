from __future__ import annotations

import logging
from functools import cache
from typing import TYPE_CHECKING, Any, TypeVar

from redsun.errors import HookError, PluginError

from .._manifest import OWN_PLUGIN, discover, import_class, registered

if TYPE_CHECKING:
    from collections.abc import Mapping

    from .._config import ComponentEntry
    from .._manifest import ListedClass, PluginManifest

__all__ = [
    "installed",
    "load_providers",
    "manifest",
    "resolve",
    "service_entry",
]

T = TypeVar("T")

logger = logging.getLogger("redsun")


class PluginNotFound(PluginError):
    """Raised when an entry names a plugin no distribution registers, or an id its manifest does not list."""


def resolve(plugin_name: str | None, plugin_id: str | None, group: str) -> type | None:
    """Return the class a configuration entry names, or `None`.

    An entry naming no plugin is not a plugin entry and yields `None`.

    Parameters
    ----------
    plugin_name
        The entry's `plugin_name`, `None` when it gives none.
    plugin_id
        The entry's `plugin_id`, `None` when it gives none.
    group
        Manifest section to look in: `devices`, `presenters`, `views`, `stacks` or
        `providers`.

    Raises
    ------
    PluginError
        If the plugin, the group, the id or the class path does not resolve.
    """
    if plugin_name is None or plugin_id is None:
        return None
    path = class_path(plugin_name, plugin_id, group)
    try:
        return import_class(path)
    except (ImportError, TypeError) as e:
        raise PluginError(f"cannot import {path!r}: {e}") from e


def load_providers(providers: Mapping[str, ComponentEntry]) -> dict[str, type]:
    """Return the shared-service classes a `providers` section names, by entry name.

    A session assembled from a file gets a plugin's shared services this way,
    without naming them in Python. A provider is an ordinary class: its
    constructor is filled from the session the way a component's is, and every
    method it marks with `provides` registers a value under the type that
    method returns.

    An entry that names no plugin, or does not resolve, is logged and left
    out.
    """
    found: dict[str, type] = {}
    for name, entry in providers.items():
        try:
            cls = resolve(entry.plugin_name, entry.plugin_id, "providers")
        except PluginError as e:
            logger.error("Failed to load provider '%s': %s", name, e)
            continue
        if cls is None:
            logger.warning("Provider '%s' names no plugin, and is left out", name)
            continue
        found[name] = cls
    return found


def service_entry(entry: ComponentEntry) -> dict[str, Any]:
    """Return the keywords a `services` entry gives, its plugin's included.

    An entry naming a plugin takes `module`, `args`, `ready`,
    `startup_timeout` and `stop_timeout` from the plugin's manifest, under
    anything the entry itself gives.

    Raises
    ------
    PluginError
        If the plugin does not resolve.
    """
    own = dict(entry.model_extra or {})
    if entry.plugin_name is None or entry.plugin_id is None:
        return own
    services = manifest(entry.plugin_name).services
    listed = listed_item(services, entry.plugin_name, entry.plugin_id, "services")
    return {**listed.model_dump(exclude_none=True, exclude={"description"}), **own}


@cache
def installed() -> dict[str, PluginManifest]:
    """Return every installed manifest that validates, read once until cleared.

    Reading them scans every installed distribution, so a session reading
    many entries reads the manifests once. `Session.build` clears the cache
    before it reads the configuration, so a build sees plugins installed since
    the last one. A manifest that does not validate is logged and left out.
    """
    return discover()


def manifest(plugin_name: str) -> PluginManifest:
    """Return *plugin_name*'s manifest.

    Raises
    ------
    PluginError
        If the plugin is not installed, or its manifest was left out.
    """
    found = installed()
    if plugin_name not in found:
        known = ", ".join(sorted(found)) or "none"
        # a registered plugin whose manifest was skipped is installed, so not missing
        error = PluginError if registered(plugin_name) else PluginNotFound
        raise error(
            f"plugin {plugin_name!r} is not installed, or its manifest is invalid. "
            f"Installed: {known}"
        )
    return found[plugin_name]


def class_path(plugin_name: str, plugin_id: str, group: str) -> str:
    """Return the class path *plugin_name*'s manifest lists as *plugin_id* under *group*.

    Raises
    ------
    PluginError
        If the plugin is not installed, or its manifest has no such entry.
    """
    entries: dict[str, ListedClass] = getattr(manifest(plugin_name), group)
    return listed_item(entries, plugin_name, plugin_id, group).class_path


def listed_title(plugin_name: str | None, plugin_id: str | None) -> str | None:
    """Return the title a configuration entry's manifest gives its view, if any.

    An entry naming no plugin has no manifest entry and yields `None`.

    Raises
    ------
    PluginError
        If the plugin is not installed, or its manifest lists no such view.
    """
    if plugin_name is None or plugin_id is None:
        return None
    views = manifest(plugin_name).views
    return listed_item(views, plugin_name, plugin_id, "views").title


def class_path_of(name: str) -> str:
    """Return the class path a hook provider's name stands for.

    A class path stands for itself, and a short name for the provider
    `redsun` lists under it.

    Raises
    ------
    HookError
        If *name* is a short name `redsun` does not list.
    """
    if ":" in name:
        return name
    hooks = manifest(OWN_PLUGIN).hooks
    if name not in hooks:
        known = ", ".join(sorted(hooks)) or "none"
        raise HookError(f"unknown hook provider {name!r}; built-in names: {known}")
    return hooks[name].class_path


def listed_item(
    items: Mapping[str, T], plugin_name: str, plugin_id: str, group: str
) -> T:
    """Return *plugin_id* from the *group* section of *plugin_name*'s manifest.

    Raises
    ------
    PluginError
        If *items* has no such entry.
    """
    if plugin_id not in items:
        known = ", ".join(sorted(items)) or "none"
        raise PluginNotFound(
            f"plugin {plugin_name!r} declares no {group[:-1]} {plugin_id!r}. "
            f"Its {group}: {known}"
        )
    return items[plugin_id]
