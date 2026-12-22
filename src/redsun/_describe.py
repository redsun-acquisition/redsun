"""Describe the keys each installed device, presenter and view takes."""

from __future__ import annotations

import warnings
from typing import TYPE_CHECKING, Any, Final, get_args

from pydantic import BaseModel, PydanticUserError, create_model
from pydantic.json_schema import PydanticJsonSchemaWarning

from redsun.errors import PluginError

from ._config import DeviceEntry, PresenterEntry, ViewEntry, session_file_schema_with
from ._manifest import ListedDevice, survey
from ._reports import (
    Described,
    DescribedGroup,
    DescribeReport,
    Refusal,
    manifest_refusal,
    suggestion_refusals,
)
from .session._base import HELD
from .session._declarations import SESSION_KEYWORDS
from .session._factories import parameters_of
from .session._plugins import installed, resolve

if TYPE_CHECKING:
    from collections.abc import Collection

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


def describe_report() -> DescribeReport:
    """Return the keys each installed device, presenter and view takes, and the schema of a session file naming them."""
    # the classes are looked up in the plugins installed now, as a build does
    installed.cache_clear()
    refusals: list[Refusal] = []
    records: list[dict[str, Any]] = []
    describable: list[tuple[dict[str, Any], type[BaseModel], Parameters]] = []
    for found in survey():
        if found.manifest is None:
            refusals.append(manifest_refusal(found))
            continue
        refusals.extend(suggestion_refusals(found.name, found.manifest))
        for group, plugin_id, listed in listed_entries(found.manifest):
            record, model = described(
                found.name, group, plugin_id, listed, found.manifest.services.keys()
            )
            records.append(record)
            if model is not None:
                describable.append((record, *model))
    # a default pydantic cannot write as JSON is left out of the schema
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", PydanticJsonSchemaWarning)
        schema, keys = session_file_schema_with([m for _, m, _ in describable])
    definitions = schema["$defs"]
    held: dict[str, list[dict[str, Any]]] = {group: [] for group in GROUPS}
    shaped: set[str] = set()
    for (record, _, parameters), key in zip(describable, keys, strict=True):
        # entries naming one class get one key, which is shaped once
        if key not in shaped:
            entry_schema(definitions[key], record["group"], parameters)
            shaped.add(key)
        record["definition"] = key
        record["notes"] = {
            **parameters.notes,
            **unwritable_defaults(parameters, definitions[key]),
        } or None
        held[record["group"]].append(
            {
                "if": {
                    "properties": {
                        "plugin_name": {"const": record["plugin_name"]},
                        "plugin_id": {"const": record["plugin_id"]},
                    },
                    "required": ["plugin_name", "plugin_id"],
                },
                "then": {"$ref": f"#/$defs/{key}"},
            }
        )
    for group, items in held.items():
        mapping = schema["properties"][group]["anyOf"][0]
        mapping["additionalProperties"] = {
            "allOf": [mapping["additionalProperties"], *items]
        }
    return DescribeReport.model_validate(
        {
            "refusals": refusals,
            "components": [Described.model_validate(r) for r in records],
            "schema": schema,
        }
    )


def listed_entries(manifest: PluginManifest) -> list[tuple[str, str, ListedClass]]:
    """Return the group, id and entry of each entry `describe_report` describes."""
    return [
        (group, entry_id, listed)
        for group in GROUPS
        for entry_id, listed in sorted(getattr(manifest, group).items())
    ]


def described(
    plugin_name: str,
    group: str,
    plugin_id: str,
    listed: ListedClass,
    services: Collection[str],
) -> tuple[dict[str, Any], tuple[type[BaseModel], Parameters] | None]:
    """Return the record of one entry, and its model with the parameters it reads when its class can be described.

    A device's record keeps only the suggestions naming one of *services*, the
    ids of the services its manifest lists.
    """
    record: dict[str, Any] = {
        "plugin_name": plugin_name,
        "group": group,
        "plugin_id": plugin_id,
        "class": listed.class_path,
    }
    if isinstance(listed, ListedDevice):
        record["suggested_services"] = {
            keyword: service_id
            for keyword, service_id in (listed.suggested_services or {}).items()
            if service_id in services
        }
    try:
        cls = resolve(plugin_name, plugin_id, group)
        if cls is None:
            raise PluginError(f"{plugin_name!r} names no class for {plugin_id!r}")
        parameters = parameters_of(cls, HELD, device=group == "devices")
    # importing a plugin's module runs its code: qtpy raises ValueError for a QT_API it does not know
    except (
        AttributeError,
        ImportError,
        PluginError,
        RuntimeError,
        TypeError,
        ValueError,
    ) as error:
        return {**record, "status": "failed", "reason": str(error)}, None
    record["notes"] = parameters.notes or None
    try:
        model = entry_model(cls, group, parameters)
        # alone first, so a class whose schema cannot be written fails by itself
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", PydanticJsonSchemaWarning)
            model.model_json_schema()
    except (PydanticUserError, TypeError, ValueError) as error:
        return {**record, "status": "failed", "reason": str(error)}, None
    refused = parameters.refusal is not None
    record["status"] = "failed" if refused else "passed"
    record["reason"] = parameters.refusal
    return record, (model, parameters)


def entry_model(cls: type, group: str, parameters: Parameters) -> type[BaseModel]:
    """Return the model of an entry naming *cls*: the group's keys and the constructor's."""
    # mypy checks an unpacked dict against create_model's own keywords too
    fields: dict[str, Any] = dict(parameters.fields)
    model: type[BaseModel] = create_model(
        f"{cls.__name__}Entry",
        __base__=ENTRY_MODELS[group],
        __module__=cls.__module__,
        # pydantic gives models with identical schemas one key, and the class's
        # path keeps two classes of one name and the same keys apart
        __doc__=f"{cls.__module__}:{cls.__qualname__}",
        **fields,
    )
    return model


def entry_schema(schema: dict[str, Any], group: str, parameters: Parameters) -> None:
    """Shape the generated *schema* of an entry model as `redsun describe` prints it.

    A model-type key the session may fill is not required, and neither is a
    device keyword a service may fill, unless its type is a model, which a
    service's prefix cannot give. `services` maps only keywords the class
    takes and the session does not fill.
    """
    schema.pop("description", None)
    properties = schema.setdefault("properties", {})
    required = [
        key for key in schema.get("required", []) if key not in parameters.shareable
    ]
    if group == "devices":
        # a service gives a prefix string, which a model type refuses
        required = [
            key
            for key in required
            if key not in parameters.fields or key in parameters.models
        ]
        mapped = (
            {"not": {"enum": list(SESSION_KEYWORDS)}}
            if parameters.open
            else {"enum": list(parameters.fields)}
        )
        properties["services"]["propertyNames"] = mapped
    schema["required"] = ["plugin_name", "plugin_id", *required]
    schema["additionalProperties"] = parameters.open


def unwritable_defaults(
    parameters: Parameters, schema: dict[str, Any]
) -> dict[str, str]:
    """Return the note for each key whose default *schema* leaves out, since JSON cannot hold it.

    A key with a note already keeps it, followed by this one.
    """
    properties = schema.get("properties", {})
    note = "its default cannot be written as JSON"
    return {
        key: f"{parameters.notes[key]}; {note}" if key in parameters.notes else note
        for key, (_, default) in parameters.fields.items()
        if default is not ... and key in properties and "default" not in properties[key]
    }
