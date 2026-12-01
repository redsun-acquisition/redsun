"""What loading a session file refuses, and what its JSON schema refuses."""

from __future__ import annotations

import re
from typing import Any

import jsonschema
import pydantic
import pytest

from redsun import ConfigurationError
from redsun._config import session_file_schema, validate_session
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
    ("section", "valid"),
    [
        pytest.param({"presenters": {"p": ENTRY}}, True, id="both"),
        pytest.param({"presenters": {"p": {"x": 1}}}, True, id="neither"),
        pytest.param(
            {"presenters": {"p": {"plugin_name": "redsun"}}}, False, id="name"
        ),
        pytest.param({"views": {"v": {"plugin_id": "log"}}}, False, id="id"),
        pytest.param(
            {"devices": {"d": {**ENTRY, "plugin_idd": "x"}}}, False, id="misspelled"
        ),
    ],
)
def test_the_schema_pairs_the_plugin_keys_as_loading_does(
    section: dict[str, Any], valid: bool
) -> None:
    """Refuse one plugin key without the other, and a misspelled one, in the schema."""
    document = {"session": "s", **section}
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
    ],
    ids=["device-title", "stack-title", "unknown-key", "empty-title", "no-class"],
)
def test_a_manifest_entry_refuses_what_it_does_not_take(
    manifest: dict[str, Any],
) -> None:
    """Refuse a manifest entry with a key its group does not take, an empty title or no class, in the model and the schema."""
    with pytest.raises(pydantic.ValidationError):
        PluginManifest.model_validate(manifest)
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(manifest, PluginManifest.model_json_schema())


@pytest.mark.parametrize(
    "devices",
    [
        {"board": {"class": "m:Board", "suggested_service": "ioc"}},
        {"board": {"class": "m:Board", "suggested_services": {"prefix": "ioc"}}},
    ],
    ids=["one", "by-keyword"],
)
def test_a_device_may_suggest_a_service_its_manifest_lists(
    devices: dict[str, Any],
) -> None:
    """Accept a device suggesting a service the manifest lists, in the model and the schema."""
    manifest = {"devices": devices, "services": {"ioc": {"module": "m.ioc"}}}

    PluginManifest.model_validate(manifest)
    jsonschema.validate(manifest, PluginManifest.model_json_schema())


@pytest.mark.parametrize(
    ("device", "message"),
    [
        (
            {"suggested_service": "ioc", "suggested_services": {"prefix": "ioc"}},
            "give suggested_service or suggested_services, not both",
        ),
        (
            {"suggested_service": "gone"},
            "device 'board' suggests service 'gone', which services does not list",
        ),
    ],
    ids=["both", "unlisted"],
)
def test_a_device_suggestion_the_manifest_cannot_follow_is_refused(
    device: dict[str, Any], message: str
) -> None:
    """Refuse a device giving both suggestion keys, or suggesting a service its manifest does not list."""
    manifest = {
        "devices": {"board": {"class": "m:Board", **device}},
        "services": {"ioc": {"module": "m.ioc"}},
    }

    with pytest.raises(pydantic.ValidationError, match=re.escape(message)):
        PluginManifest.model_validate(manifest)


def test_the_manifest_schema_refuses_both_suggestion_keys() -> None:
    """Refuse a device giving both suggestion keys, in the schema."""
    device = {
        "class": "m:Board",
        "suggested_service": "ioc",
        "suggested_services": {"prefix": "ioc"},
    }

    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(
            {"devices": {"board": device}}, PluginManifest.model_json_schema()
        )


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


def test_the_manifest_schema_lists_the_formats_read() -> None:
    """Accept a manifest for a format this redsun reads, and refuse another, in the schema."""
    schema = PluginManifest.model_json_schema()
    jsonschema.validate({"schema_version": 1.0}, schema)
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate({"schema_version": 2.0}, schema)
