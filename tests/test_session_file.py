"""What loading a session file refuses, and what its JSON schema refuses."""

from __future__ import annotations

import re
from typing import Any

import jsonschema
import pydantic
import pytest

from redsun import ConfigurationError
from redsun._config import (
    load,
    session_file_schema,
    session_file_schema_with,
    validate_session,
)
from redsun._manifest import PluginManifest

ENTRY = {"plugin_name": "redsun", "plugin_id": "positioner"}


@pytest.mark.parametrize(
    ("section", "where"),
    [
        *(
            pytest.param(
                {"presenters": {"p": {**ENTRY, "workers": workers}}},
                "presenters.p.workers",
                id=f"workers-{workers!r}",
            )
            for workers in (0, -3, "four", True, 2.5)
        ),
        pytest.param(
            {"views": {"v": {**ENTRY, "workers": 0}}}, "views.v.workers", id="view"
        ),
        pytest.param({"actions": 12}, "actions", id="actions-not-a-list"),
        pytest.param({"actions": [["note"]]}, "actions.0", id="action-not-a-mapping"),
        pytest.param({"color_scheme": [1]}, "color_scheme", id="color-scheme"),
        pytest.param({"color_scheme": "sepia"}, "color_scheme", id="unknown-scheme"),
    ],
)
def test_loading_refuses_a_value_the_build_would(
    section: dict[str, Any], where: str
) -> None:
    """Refuse at load a `workers`, `actions` or `color_scheme` value the build would refuse."""
    with pytest.raises(ConfigurationError, match=re.escape(f"{where}: ")):
        validate_session([], {"session": "s", **section})


@pytest.mark.parametrize(
    "section",
    [
        {"presenters": {"p": {"plugin_name": "redsun"}}},
        {"views": {"v": {"plugin_id": "log"}}},
    ],
    ids=["name", "id"],
)
def test_loading_refuses_one_plugin_key_without_the_other(
    section: dict[str, Any],
) -> None:
    """Refuse at load an entry giving one plugin key without the other."""
    with pytest.raises(ConfigurationError, match="give both or neither"):
        validate_session([], {"session": "s", **section})


@pytest.mark.parametrize(
    ("section", "valid"),
    [
        pytest.param({"presenters": {"p": ENTRY}}, True, id="both"),
        pytest.param({"presenters": {"p": {"x": 1}}}, True, id="neither"),
        pytest.param(
            {"devices": {"d": {**ENTRY, "plugin_idd": "x"}}}, False, id="misspelled"
        ),
    ],
)
def test_the_schema_refuses_a_misspelled_plugin_key(
    section: dict[str, Any], valid: bool
) -> None:
    """Accept both plugin keys or neither in the schema, and refuse a misspelled one."""
    document = {"session": "s", **section}
    if valid:
        jsonschema.validate(document, session_file_schema())
    else:
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate(document, session_file_schema())


@pytest.mark.parametrize(
    ("node", "valid"),
    [
        pytest.param("image", True, id="name"),
        pytest.param({"row": ["image", "plot"]}, True, id="row"),
        pytest.param({"column": ["image", {"tabs": ["plot"]}]}, True, id="column"),
        pytest.param({"tabs": ["image"], "current": "image"}, True, id="tabs"),
        pytest.param({"stack": ["image"]}, False, id="no-kind"),
    ],
)
def test_the_schema_reads_each_kind_of_layout_node(node: object, valid: bool) -> None:
    """Accept a view's name, a row, a column and tabs as a layout node in the schema, and refuse a node of no kind."""
    document = {"session": "s", "layout": {"regions": {"center": node}}}
    if valid:
        jsonschema.validate(document, session_file_schema())
    else:
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate(document, session_file_schema())


def test_the_manifest_schema_refuses_what_is_not_a_class_path() -> None:
    """Accept `module:ClassName` in the manifest schema, and refuse a dotted path."""
    schema = PluginManifest.model_json_schema()
    jsonschema.validate({"devices": {"motor": "mylab.devices:MyMotor"}}, schema)
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate({"devices": {"motor": "mylab.devices.MyMotor"}}, schema)


@pytest.mark.parametrize(
    "manifest",
    [
        {"devices": {"motor": {"class": "mylab.devices:MyMotor", "title": "Motor"}}},
        {"stacks": {"motor": {"class": "mylab.stacks:MyStack", "title": "Motor"}}},
        {"views": {"motor": {"class": "mylab.views:MyView", "colour": "red"}}},
        {"views": {"motor": {"class": "mylab.views:MyView", "title": ""}}},
        {"views": {"motor": {"description": "No class."}}},
        {"devices": {"board": {"class": "m:Board", "suggested_service": "ioc"}}},
    ],
    ids=[
        "device-title",
        "stack-title",
        "unknown-key",
        "empty-title",
        "no-class",
        "one-suggested-service",
    ],
)
def test_a_manifest_entry_refuses_what_it_does_not_take(
    manifest: dict[str, Any],
) -> None:
    """Refuse a manifest entry with a key its group does not take, an empty title or no class, in the model and the schema."""
    with pytest.raises(pydantic.ValidationError):
        PluginManifest.model_validate(manifest)
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(manifest, PluginManifest.model_json_schema())


def test_a_device_may_suggest_a_service_its_manifest_lists() -> None:
    """Accept a device suggesting a service the manifest lists, in the model and the schema."""
    manifest = {
        "devices": {
            "board": {"class": "m:Board", "suggested_services": {"prefix": "ioc"}}
        },
        "services": {"ioc": {"module": "m.ioc"}},
    }

    PluginManifest.model_validate(manifest)
    jsonschema.validate(manifest, PluginManifest.model_json_schema())


def test_a_device_suggestion_the_manifest_cannot_follow_is_refused() -> None:
    """Refuse a device suggesting a service its manifest does not list."""
    manifest = {
        "devices": {
            "board": {"class": "m:Board", "suggested_services": {"prefix": "gone"}}
        },
        "services": {"ioc": {"module": "m.ioc"}},
    }
    message = "device 'board' suggests service 'gone', which services does not list"

    with pytest.raises(pydantic.ValidationError, match=re.escape(message)):
        PluginManifest.model_validate(manifest)


def test_the_manifest_schema_takes_an_entry_as_a_mapping() -> None:
    """Accept a class path and a mapping with a description and a view title, in the schema."""
    jsonschema.validate(
        {
            "devices": {"motor": "mylab.devices:MyMotor"},
            "views": {
                "panel": {
                    "class": "mylab.views:MyView",
                    "title": "Panel",
                    "description": "Buttons to step a stage.",
                }
            },
        },
        PluginManifest.model_json_schema(),
    )


def test_the_session_file_schema_does_not_depend_on_the_frontends_installed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Write the same session-file schema whatever frontends this environment registers."""
    before = session_file_schema()
    monkeypatch.setattr("redsun._config.frontends", dict)
    assert session_file_schema() == before


@pytest.mark.parametrize(
    "name",
    ["ComponentEntry", "DeviceEntry", "PresenterEntry", "ViewEntry", "StackEntry"],
)
def test_an_open_entry_keeps_its_other_keys_as_a_map(name: str) -> None:
    """Write `additionalProperties: {}` on an open entry, which a type generator reads as a map keeping the constructor keys."""
    assert session_file_schema()["$defs"][name]["additionalProperties"] == {}


@pytest.mark.parametrize("given", [1, 1.0])
def test_the_session_file_schema_lists_the_formats_read(given: object) -> None:
    """Accept a session file for a format this redsun reads, written `1` or `1.0`, and refuse another, in the schema."""
    schema = session_file_schema()
    jsonschema.validate({"session": "s", "schema_version": given}, schema)
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate({"session": "s", "schema_version": 2}, schema)


@pytest.mark.parametrize("given", [1, 1.0])
def test_the_manifest_schema_lists_the_formats_read(given: object) -> None:
    """Accept a manifest for a format this redsun reads, written `1` or `1.0`, and refuse another, in the schema."""
    schema = PluginManifest.model_json_schema()
    jsonschema.validate({"schema_version": given}, schema)
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate({"schema_version": 2}, schema)


@pytest.mark.parametrize("given", [1, 1.0])
def test_a_whole_number_version_loads_as_an_integer(given: object) -> None:
    """Read `schema_version` written as `1` or `1.0` as the integer `1`."""
    loaded = validate_session([], {"session": "s", "schema_version": given})
    assert loaded.schema_version == 1 and type(loaded.schema_version) is int


@pytest.mark.parametrize("given", [1.5, "1", True, 2])
def test_loading_refuses_a_version_it_does_not_read(given: object) -> None:
    """Refuse a `schema_version` that is a fraction, a string, a boolean or a format this redsun does not read."""
    with pytest.raises(ConfigurationError, match=re.escape("schema_version: ")):
        validate_session([], {"session": "s", "schema_version": given})


def test_loading_names_the_version_it_reads() -> None:
    """Name the version this redsun reads when refusing another."""
    with pytest.raises(
        ConfigurationError,
        match=re.escape("schema_version: this redsun reads 1, not 2"),
    ):
        validate_session([], {"session": "s", "schema_version": 2})


def test_an_old_and_a_new_file_layered_together_load() -> None:
    """Load a file saying `1.0` under one saying `1`, since both name the same format."""
    loaded = validate_session(
        [], load([{"session": "s", "schema_version": 1.0}, {"schema_version": 1}])
    )
    assert loaded.schema_version == 1


@pytest.mark.parametrize("given", [1, 1.0])
def test_a_whole_number_manifest_version_loads_as_an_integer(given: object) -> None:
    """Read a manifest's `schema_version` written as `1` or `1.0` as the integer `1`."""
    manifest = PluginManifest.model_validate({"schema_version": given})
    assert manifest.schema_version == 1 and type(manifest.schema_version) is int


@pytest.mark.parametrize("given", [1.5, "1", True, 2])
def test_a_manifest_version_it_does_not_read_is_refused(given: object) -> None:
    """Refuse a manifest `schema_version` that is a fraction, a string, a boolean or a format this redsun does not read."""
    with pytest.raises(pydantic.ValidationError, match="schema_version"):
        PluginManifest.model_validate({"schema_version": given})


@pytest.mark.parametrize(
    ("name", "document"),
    [
        ("ComponentEntry", {"services": {"ioc": {"plugin_nme": "x"}}}),
        ("HookEntry", {"hooks": {"setup": {"plugin_nme": "x"}}}),
    ],
)
def test_a_model_named_like_a_session_file_definition_keeps_both(
    name: str, document: dict[str, Any]
) -> None:
    """Give a model named like one of the session file's own definitions a key of its own, and keep the session file's references on redsun's."""
    clashing = pydantic.create_model(
        name, __module__="mylab.devices", gain=(float, 1.0)
    )
    schema, [key] = session_file_schema_with([clashing])

    assert schema["$defs"][key]["properties"]["gain"]["default"] == 1.0
    assert not jsonschema.Draft202012Validator(schema).is_valid(document)
