"""Tests for describing the keys a plugin's components take."""

from __future__ import annotations

from importlib.metadata import EntryPoint
from typing import TYPE_CHECKING, Any
from unittest import mock

import pytest
from jsonschema import Draft202012Validator

from redsun import Session
from redsun._check import check_report
from redsun._describe import describe_report
from redsun.catalog import CatalogAddress
from redsun.compute._pool import PoolExecutor
from redsun.injection import Registry
from redsun.injection._registry import SESSION
from redsun.session._base import HELD

if TYPE_CHECKING:
    from collections.abc import Callable, Generator
    from pathlib import Path

    from redsun._reports import CheckReport, DescribeReport


@pytest.fixture
def a_plugin_naming_a_missing_class(tmp_path: Path) -> Generator[None, None, None]:
    """Present a plugin whose manifest lists a presenter class that does not exist."""
    (tmp_path / "redsun.yaml").write_text(
        "presenters:\n  gone: mock_bundle.described:Gone\n"
    )
    entry = mock.Mock(spec=EntryPoint)
    entry.name = "gone-bundle"
    entry.value = "redsun.yaml"
    entry.dist = None
    with (
        mock.patch("redsun._manifest.entry_points", return_value=[entry]),
        mock.patch("redsun._manifest.files", side_effect=lambda _: tmp_path),
    ):
        yield


def schema_of(report: DescribeReport, plugin_id: str) -> dict[str, Any]:
    """Return the schema the report gives the component *plugin_id*."""
    [component] = [c for c in report.components if c.plugin_id == plugin_id]
    assert component.json_schema is not None
    return component.json_schema


def check_of(device: dict[str, object]) -> CheckReport:
    """Return the check of a session declaring *device* as `d`, beside a service `ioc`."""
    return check_report(
        [
            {
                "session": "s",
                "services": {
                    "ioc": {"plugin_name": "mock-bundle", "plugin_id": "stand-in"}
                },
                "devices": {"d": device},
            }
        ]
    )


def test_held_lists_every_type_the_session_holds_itself() -> None:
    """Fail when the session registers a type under its own name that `HELD` misses."""
    seen: set[object] = set()

    class Recording(Registry):
        def register(
            self, key: object, factory: Callable[[], object], *, owner: str
        ) -> None:
            if owner == SESSION:
                seen.add(key)
            super().register(key, factory, owner=owner)

    class Empty(Session):
        def make_registry(self) -> Registry:
            return Recording()

    session = Empty({"session": "held"})
    session.build()
    session.shutdown()

    executors = {
        key for key in seen if isinstance(key, type) and issubclass(key, PoolExecutor)
    }
    assert seen - executors <= HELD
    assert HELD - seen <= {CatalogAddress}


def test_a_plugin_is_described_entry_by_entry(mock_plugin: None) -> None:
    """Describe each component of the mock bundle, with its schema and notes."""
    report = describe_report("mock-bundle")

    by_id = {c.plugin_id: c for c in report.components}
    described = by_id["described"]
    assert described.status == "failed"
    assert described.reason is not None and "Unavailable" in described.reason
    schema = described.json_schema
    assert schema is not None
    step = schema["properties"]["step"]
    assert step["title"] == "Step" and step["unit"] == "um"
    assert step["exclusiveMinimum"] == 0 and step["default"] == 1.0
    assert schema["properties"]["mode"]["enum"] == ["fast", "fine"]
    assert "default" not in schema["properties"]["marker"]
    assert schema["properties"]["plugin_id"] == {"const": "described"}
    assert sorted(schema["required"]) == ["plugin_id", "plugin_name"]
    assert set(described.notes or {}) == {"scale", "missing", "marker"}
    assert report.refusals == []
    failed = {c.plugin_id for c in report.components if c.status == "failed"}
    assert failed == {"described", "mapped", "unreadable"}


def test_a_component_that_builds_keeps_its_notes(mock_plugin: None) -> None:
    """Keep the notes of a component that builds on it, and refuse nothing."""
    report = describe_report("mock-bundle")

    [noted] = [c for c in report.components if c.plugin_id == "noted"]
    assert noted.status == "passed"
    assert set(noted.notes or {}) == {"gain", "later"}
    assert report.refusals == []


def test_a_default_json_cannot_hold_is_noted(mock_plugin: None) -> None:
    """Note a parameter whose default the schema leaves out, so it reads as neither required nor defaulted."""
    report = describe_report("mock-bundle")
    [described] = [c for c in report.components if c.plugin_id == "described"]

    assert (described.notes or {})["marker"] == "its default cannot be written as JSON"
    assert "marker" not in schema_of(report, "described")["required"]


def test_a_noted_key_whose_default_json_cannot_hold_keeps_both_notes(
    mock_plugin: None,
) -> None:
    """Follow the note of a key whose schema is incomplete with the note that its default cannot be written as JSON."""
    report = describe_report("mock-bundle")
    [modelled] = [c for c in report.components if c.plugin_id == "modelled"]

    assert (modelled.notes or {})["unset"].endswith(
        "; its default cannot be written as JSON"
    )


def test_a_device_keyword_a_service_may_fill_is_not_required(mock_plugin: None) -> None:
    """Leave a device keyword a service may fill out of `required`, with no default, no note and no rule between keys."""
    report = describe_report("mock-bundle")
    [prefixed] = [c for c in report.components if c.plugin_id == "prefixed"]
    schema = schema_of(report, "prefixed")

    assert schema["required"] == ["plugin_name", "plugin_id"]
    assert "default" not in schema["properties"]["prefix"]
    assert "prefix" not in (prefixed.notes or {})
    assert "allOf" not in schema


@pytest.mark.parametrize(
    ("plugin_id", "entry"),
    [
        ("prefixed", {"prefix": "X:", "services": {"gain": "ioc"}}),
        ("prefixed", {"prefix": "X:", "services": {"name": "ioc"}}),
        ("open", {"prefix": "X:", "services": {"path_provider": "ioc"}}),
    ],
    ids=[
        "keyword-not-taken",
        "session-keyword",
        "session-keyword-of-open-class",
    ],
)
def test_a_device_schema_refuses_a_services_key_the_build_refuses(
    mock_plugin: None, plugin_id: str, entry: dict[str, object]
) -> None:
    """Refuse in the described schema a `services` keyword the class does not take or the session fills."""
    device = {"plugin_name": "mock-bundle", "plugin_id": plugin_id, **entry}
    schema = schema_of(describe_report("mock-bundle"), plugin_id)
    report = check_of(device)

    assert not Draft202012Validator(schema).is_valid(device)
    failed = [c.name for c in report.components if c.status == "failed"]
    refused = [(r.kind, "device 'd'" in r.message) for r in report.refusals]
    assert failed == ["d"] or refused == [("session", True)]


@pytest.mark.parametrize(
    ("plugin_id", "entry"),
    [
        ("prefixed", {"prefix": "X:", "service": None}),
        ("prefixed", {"service": "ioc", "services": None}),
        ("prefixed", {"service": None, "services": {"prefix": "ioc"}}),
        ("mock-stage", {"services": {"axis": "ioc"}}),
        ("open", {"prefix": "X:", "services": {"gain": "ioc"}}),
        ("open", {"service": "ioc"}),
    ],
    ids=[
        "prefix-and-null-service",
        "service-and-null-services",
        "null-service-and-services",
        "keyword-from-service",
        "any-keyword-of-open-class",
        "prefix-of-open-class",
    ],
)
def test_a_device_schema_accepts_what_the_build_accepts(
    mock_plugin: None, plugin_id: str, entry: dict[str, object]
) -> None:
    """Accept in the described schema a device entry the build accepts, with `service` or `services` null."""
    device = {"plugin_name": "mock-bundle", "plugin_id": plugin_id, **entry}
    schema = schema_of(describe_report("mock-bundle"), plugin_id)
    report = check_of(device)

    assert Draft202012Validator(schema).is_valid(device)
    assert [c.status for c in report.components if c.name == "d"] == ["passed"]


@pytest.mark.parametrize(
    ("entry", "valid"),
    [
        ({}, False),
        ({"calibration": {"offset": 1.0}}, True),
        ({"services": {"calibration": "ioc"}}, False),
    ],
    ids=["missing", "given", "service"],
)
def test_a_device_takes_a_model_type_key_from_the_file(
    mock_plugin: None, entry: dict[str, object], valid: bool
) -> None:
    """Require a device's model-type key in the file, since neither the session nor a service fills it."""
    report = describe_report("mock-bundle")

    full = {
        "plugin_name": "mock-bundle",
        "plugin_id": "calibrated",
        "prefix": "X:",
        **entry,
    }
    schema = schema_of(report, "calibrated")
    assert Draft202012Validator(schema).is_valid(full) is valid
    assert "calibration" in schema["required"]


@pytest.mark.parametrize("key", ["maybe", "later"])
def test_a_service_gives_no_device_key_whose_type_is_a_model(
    mock_plugin: None, key: str
) -> None:
    """Refuse a service for a device key typed as an optional model, or as a model whose schema `pydantic` cannot write."""
    schema = schema_of(describe_report("mock-bundle"), "modelled")
    entry = {
        "plugin_name": "mock-bundle",
        "plugin_id": "modelled",
        "prefix": "X:",
        "maybe": None,
        "later": 1.0,
    }
    del entry[key]

    assert key in schema["required"]
    assert not Draft202012Validator(schema).is_valid(
        {**entry, "services": {key: "ioc"}}
    )


@pytest.mark.parametrize(("step", "valid"), [(0, False), (2, True)])
def test_a_limit_is_enforced_by_the_schema(
    mock_plugin: None, step: float, valid: bool
) -> None:
    """Refuse a value the constructor's limit excludes, and accept one it allows."""
    schema = schema_of(describe_report("mock-bundle"), "described")

    full = {"plugin_name": "mock-bundle", "plugin_id": "described", "step": step}
    assert Draft202012Validator(schema).is_valid(full) is valid


def test_an_unknown_plugin_is_a_manifest_refusal(mock_plugin: None) -> None:
    """Report a plugin that is not installed, with no components."""
    report = describe_report("nope")

    assert [(p.kind, p.where) for p in report.refusals] == [("manifest", "nope")]
    assert report.components == []


def test_a_class_that_cannot_be_imported_fails(
    a_plugin_naming_a_missing_class: None,
) -> None:
    """Fail a component whose class does not import, with no schema."""
    [gone] = describe_report("gone-bundle").components

    assert gone.status == "failed"
    assert gone.json_schema is None
    assert gone.reason is not None and "Gone" in gone.reason


def test_a_device_record_gives_the_services_its_manifest_suggests(
    mock_plugin: None,
) -> None:
    """Give each device the services its manifest suggests by keyword, empty when none, and nothing on other groups."""
    by_id = {c.plugin_id: c for c in describe_report("mock-bundle").components}

    assert by_id["served"].suggested_services == {"prefix": "stand-in"}
    assert by_id["prefixed"].suggested_services == {}
    assert by_id["described"].suggested_services is None
