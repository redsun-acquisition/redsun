"""Describe the keys a plugin's devices, presenters and views take."""

from __future__ import annotations

import warnings
from typing import TYPE_CHECKING, Any, Final, get_args

from pydantic import BaseModel, PydanticUserError, create_model
from pydantic.json_schema import PydanticJsonSchemaWarning

from redsun.errors import PluginError

from ._config import DeviceEntry, PresenterEntry, ViewEntry
from ._manifest import ListedDevice, survey
from ._reports import (
    Described,
    DescribedGroup,
    DescribeReport,
    Refusal,
)
from .session._base import HELD
from .session._declarations import SESSION_KEYWORDS
from .session._factories import is_model, parameters_of
from .session._plugins import installed, resolve

if TYPE_CHECKING:
    from ._manifest import ListedClass, PluginManifest
    from .session._factories import Parameters

GROUPS: Final = get_args(DescribedGroup)
"""The groups of a manifest `describe_report` describes, in the order it lists them."""

ENTRY_MODELS: Final[dict[str, type[BaseModel]]] = {
    "devices": DeviceEntry,
    "presenters": PresenterEntry,
    "views": ViewEntry,
}
"""The session-file model of each group's entries, whose keys every entry takes."""


def describe_report(plugin_name: str) -> DescribeReport:
    """Return the keys each device, presenter and view of *plugin_name* takes."""
    # the classes are looked up in the plugins installed now, as a build does
    installed.cache_clear()
    found = next((f for f in survey() if f.name == plugin_name), None)
    if found is None or found.manifest is None:
        message = (
            found.problem
            if found is not None
            else f"no installed plugin is named {plugin_name!r}"
        )
        return DescribeReport(
            plugin_name=plugin_name,
            refusals=[Refusal(kind="manifest", where=plugin_name, message=message)],
        )
    components = [
        described(plugin_name, group, entry_id, listed)
        for group, entry_id, listed in listed_entries(found.manifest)
    ]
    return DescribeReport(plugin_name=plugin_name, components=components)


def listed_entries(manifest: PluginManifest) -> list[tuple[str, str, ListedClass]]:
    """Return the group, id and entry of each entry `describe_report` describes."""
    return [
        (group, entry_id, listed)
        for group in GROUPS
        for entry_id, listed in sorted(getattr(manifest, group).items())
    ]


def described(
    plugin_name: str, group: str, plugin_id: str, listed: ListedClass
) -> Described:
    """Return the description of one entry."""
    record: dict[str, Any] = {
        "group": group,
        "plugin_id": plugin_id,
        "class": listed.class_path,
    }
    if isinstance(listed, ListedDevice):
        record["suggested_services"] = listed.suggested_services or {}
    try:
        cls = resolve(plugin_name, plugin_id, group)
        if cls is None:
            raise PluginError(f"{plugin_name!r} names no class for {plugin_id!r}")
        parameters = parameters_of(cls, HELD, device=group == "devices")
    except (PluginError, TypeError) as error:
        return Described.model_validate(
            {**record, "status": "failed", "reason": str(error)}
        )
    record["notes"] = parameters.notes or None
    try:
        schema = entry_schema(
            entry_model(cls, group, parameters),
            group,
            plugin_name,
            plugin_id,
            parameters,
        )
    except (PydanticUserError, TypeError, ValueError) as error:
        return Described.model_validate(
            {**record, "status": "failed", "reason": str(error)}
        )
    refused = parameters.refusal is not None
    return Described.model_validate(
        {
            **record,
            "status": "failed" if refused else "passed",
            "schema": schema,
            "reason": parameters.refusal,
        }
    )


def entry_model(cls: type, group: str, parameters: Parameters) -> type[BaseModel]:
    """Return the model of an entry naming *cls*: the group's keys and the constructor's."""
    # mypy checks an unpacked dict against create_model's own keywords too
    fields: dict[str, Any] = dict(parameters.fields)
    model: type[BaseModel] = create_model(
        f"{cls.__name__}Entry", __base__=ENTRY_MODELS[group], **fields
    )
    return model


def entry_schema(
    model: type[BaseModel],
    group: str,
    plugin_name: str,
    plugin_id: str,
    parameters: Parameters,
) -> dict[str, Any]:
    """Return the JSON Schema of an entry *model* describes, as `redsun describe` prints it.

    The plugin keys are fixed to this entry. A model-type key the session may
    fill is not required. A required keyword of a device may also come from
    a service, through `services` or, for `prefix`, through `service`, unless
    its type is a model, which a service's prefix cannot give. A device entry
    giving a keyword both ways, or `service` together with `services` or
    `prefix`, is refused, and so is a `services` key the class does not take
    or the session fills itself, and a `service` for a class that takes no
    `prefix`.
    """
    # a default pydantic cannot write as JSON is left out of the schema
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", PydanticJsonSchemaWarning)
        schema = model.model_json_schema()
    schema.pop("description", None)
    properties = schema.setdefault("properties", {})
    properties["plugin_name"] = {"const": plugin_name}
    properties["plugin_id"] = {"const": plugin_id}
    required = [
        key for key in schema.get("required", []) if key not in parameters.shareable
    ]
    if group == "devices":
        # a service gives a prefix string, which a model type refuses
        keywords = [
            key
            for key in required
            if key in parameters.fields and not is_model(parameters.fields[key][0])
        ]
        required = [key for key in required if key not in keywords]
        mapped = (
            {"not": {"enum": list(SESSION_KEYWORDS)}}
            if parameters.open
            else {"enum": list(parameters.fields)}
        )
        rules: list[dict[str, Any]] = [
            *({"anyOf": alternatives(key)} for key in keywords),
            # the build lets a null `service` or `services` stand for none
            {
                "not": {
                    "required": ["service", "services"],
                    "properties": {
                        "service": {"type": "string"},
                        "services": {"type": "object"},
                    },
                }
            },
            {
                "not": {
                    "required": ["prefix", "service"],
                    "properties": {"service": {"type": "string"}},
                }
            },
            *({"not": given_both_ways(key)} for key in parameters.fields),
            {"properties": {"services": {"propertyNames": mapped}}},
        ]
        if not parameters.open and "prefix" not in parameters.fields:
            rules.append(
                {
                    "not": {
                        "required": ["service"],
                        "properties": {"service": {"type": "string"}},
                    }
                }
            )
        schema["allOf"] = rules
    schema["required"] = ["plugin_name", "plugin_id", *required]
    schema["additionalProperties"] = parameters.open
    return schema


def alternatives(keyword: str) -> list[dict[str, Any]]:
    """Return the ways a device entry can give *keyword*: itself, or through a service."""
    ways: list[dict[str, Any]] = [
        {"required": [keyword]},
        {
            "required": ["services"],
            "properties": {"services": {"type": "object", "required": [keyword]}},
        },
    ]
    if keyword == "prefix":
        ways.append(
            {"required": ["service"], "properties": {"service": {"type": "string"}}}
        )
    return ways


def given_both_ways(keyword: str) -> dict[str, Any]:
    """Return the schema of a device entry giving *keyword* itself and through `services`."""
    return {
        "required": [keyword, "services"],
        "properties": {"services": {"type": "object", "required": [keyword]}},
    }
