"""Tests for describing the keys a plugin's components take."""

from __future__ import annotations

from importlib.metadata import EntryPoint
from pathlib import Path
from typing import TYPE_CHECKING, Any
from unittest import mock

import pytest
import yaml
from jsonschema import Draft202012Validator

from redsun import Session
from redsun._check import check_report
from redsun._describe import ENTRY_MODELS, describe_report
from redsun.catalog import CatalogAddress
from redsun.compute._pool import PoolExecutor
from redsun.injection import Registry
from redsun.injection._registry import SESSION
from redsun.session._base import HELD

if TYPE_CHECKING:
    from collections.abc import Callable, Generator

    from redsun._reports import CheckReport, Described, DescribeReport

CONFIGS = Path(__file__).parent / "configs"

MOCK_BUNDLE = Path(__file__).parent / "launchable" / "mock_bundle"


@pytest.fixture
def classes_that_cannot_be_imported(tmp_path: Path) -> Generator[None, None, None]:
    """Present, beside `mock_bundle`, a plugin listing a presenter class that does not exist and one whose module raises at import."""
    (tmp_path / "redsun.yaml").write_text(
        "presenters:\n"
        "  gone: mock_bundle.described:Gone\n"
        "  raising: mock_bundle.raising:Raising\n"
    )
    entries = []
    for name in ("mock-bundle", "gone-bundle"):
        entry = mock.Mock(spec=EntryPoint)
        entry.name = name
        entry.value = "redsun.yaml"
        entry.dist = None
        entries.append(entry)

    def folder(package: str) -> Path:
        return tmp_path if package == "gone_bundle" else MOCK_BUNDLE

    with (
        mock.patch("redsun._manifest.entry_points", return_value=entries),
        mock.patch("redsun._manifest.files", side_effect=folder),
    ):
        yield


def record_of(report: DescribeReport, plugin_id: str) -> Described:
    """Return the record of the mock bundle's component *plugin_id*."""
    [record] = [
        c
        for c in report.components
        if c.plugin_name == "mock-bundle" and c.plugin_id == plugin_id
    ]
    return record


def definition_of(report: DescribeReport, plugin_id: str) -> dict[str, Any]:
    """Return the definition the report gives the mock bundle's component *plugin_id*."""
    key = record_of(report, plugin_id).definition
    assert key is not None
    definition: dict[str, Any] = report.json_schema["$defs"][key]
    return definition


def validator_of(report: DescribeReport, plugin_id: str) -> Draft202012Validator:
    """Return a validator of one entry against the definition of *plugin_id*, its references resolved in the report's schema."""
    key = record_of(report, plugin_id).definition
    return Draft202012Validator(
        {"$defs": report.json_schema["$defs"], "$ref": f"#/$defs/{key}"}
    )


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
    report = describe_report()

    described = record_of(report, "described")
    assert described.status == "failed"
    assert described.reason is not None and "Unavailable" in described.reason
    schema = definition_of(report, "described")
    step = schema["properties"]["step"]
    assert step["title"] == "Step" and step["unit"] == "um"
    assert step["exclusiveMinimum"] == 0 and step["default"] == 1.0
    assert schema["properties"]["mode"]["enum"] == ["fast", "fine"]
    assert "default" not in schema["properties"]["marker"]
    assert sorted(schema["required"]) == ["plugin_id", "plugin_name"]
    assert set(described.notes or {}) == {"scale", "missing", "marker"}
    assert report.refusals == []
    failed = {
        c.plugin_id
        for c in report.components
        if c.plugin_name == "mock-bundle" and c.status == "failed"
    }
    assert failed == {"described", "mapped", "unreadable"}


def test_a_component_that_builds_keeps_its_notes(mock_plugin: None) -> None:
    """Keep the notes of a component that builds on it, and refuse nothing."""
    report = describe_report()

    noted = record_of(report, "noted")
    assert noted.status == "passed"
    assert set(noted.notes or {}) == {"gain", "later"}
    assert report.refusals == []


def test_a_default_json_cannot_hold_is_noted(mock_plugin: None) -> None:
    """Note a parameter whose default the schema leaves out, so it reads as neither required nor defaulted."""
    report = describe_report()
    described = record_of(report, "described")

    assert (described.notes or {})["marker"] == "its default cannot be written as JSON"
    assert "marker" not in definition_of(report, "described")["required"]


def test_a_noted_key_whose_default_json_cannot_hold_keeps_both_notes(
    mock_plugin: None,
) -> None:
    """Follow the note of a key whose schema is incomplete with the note that its default cannot be written as JSON."""
    modelled = record_of(describe_report(), "modelled")

    assert (modelled.notes or {})["unset"].endswith(
        "; its default cannot be written as JSON"
    )


def test_a_device_keyword_a_service_may_fill_is_not_required(mock_plugin: None) -> None:
    """Leave a device keyword a service may fill out of `required`, with no default, no note and no rule between keys."""
    report = describe_report()
    prefixed = record_of(report, "prefixed")
    schema = definition_of(report, "prefixed")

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
    validator = validator_of(describe_report(), plugin_id)
    report = check_of(device)

    assert not validator.is_valid(device)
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
    validator = validator_of(describe_report(), plugin_id)
    report = check_of(device)

    assert validator.is_valid(device)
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
    report = describe_report()

    full = {
        "plugin_name": "mock-bundle",
        "plugin_id": "calibrated",
        "prefix": "X:",
        **entry,
    }
    assert validator_of(report, "calibrated").is_valid(full) is valid
    assert "calibration" in definition_of(report, "calibrated")["required"]


@pytest.mark.parametrize("key", ["maybe", "later"])
def test_a_service_gives_no_device_key_whose_type_is_a_model(
    mock_plugin: None, key: str
) -> None:
    """Refuse a service for a device key typed as an optional model, or as a model whose schema `pydantic` cannot write."""
    report = describe_report()
    entry = {
        "plugin_name": "mock-bundle",
        "plugin_id": "modelled",
        "prefix": "X:",
        "maybe": None,
        "later": 1.0,
    }
    del entry[key]

    assert key in definition_of(report, "modelled")["required"]
    assert not validator_of(report, "modelled").is_valid(
        {**entry, "services": {key: "ioc"}}
    )


@pytest.mark.parametrize(("step", "valid"), [(0, False), (2, True)])
def test_a_limit_is_enforced_by_the_schema(
    mock_plugin: None, step: float, valid: bool
) -> None:
    """Refuse a value the constructor's limit excludes, and accept one it allows."""
    validator = validator_of(describe_report(), "described")

    full = {"plugin_name": "mock-bundle", "plugin_id": "described", "step": step}
    assert validator.is_valid(full) is valid


def test_a_skipped_manifest_is_a_refusal_of_describe(
    a_bad_plugin_beside_a_good_one: None,
) -> None:
    """Report a manifest that was skipped, and still describe the plugin beside it."""
    report = describe_report()

    assert [(p.kind, p.where) for p in report.refusals] == [("manifest", "bad-bundle")]
    assert record_of(report, "mock-motor").status == "passed"


@pytest.mark.parametrize(
    ("plugin_id", "said"), [("gone", "Gone"), ("raising", "QT_API")]
)
def test_a_class_that_cannot_be_imported_fails(
    classes_that_cannot_be_imported: None, plugin_id: str, said: str
) -> None:
    """Fail a component whose class is missing or whose module raises, with no definition and its entries open, and describe the plugin beside it."""
    report = describe_report()
    [record] = [
        c
        for c in report.components
        if c.plugin_name == "gone-bundle" and c.plugin_id == plugin_id
    ]

    assert record.status == "failed"
    assert record.definition is None
    assert record.reason is not None and said in record.reason
    entry = {"plugin_name": "gone-bundle", "plugin_id": plugin_id, "anything": 1}
    Draft202012Validator(report.json_schema).validate({"presenters": {"p": entry}})
    assert record_of(report, "mock-motor").status == "passed"


def test_a_device_record_gives_the_services_its_manifest_suggests(
    mock_plugin: None,
) -> None:
    """Give each device the services its manifest suggests by keyword, empty when none, and nothing on other groups."""
    report = describe_report()

    assert record_of(report, "served").suggested_services == {"prefix": "stand-in"}
    assert record_of(report, "prefixed").suggested_services == {}
    assert record_of(report, "described").suggested_services is None


def test_describe_leaves_out_a_suggestion_its_manifest_does_not_list(
    a_plugin_suggesting_an_unlisted_service: None,
) -> None:
    """Refuse a suggestion of an unlisted service, and leave only that one out of the device's record."""
    report = describe_report()

    [board] = report.components
    assert (board.status, board.suggested_services) == ("passed", {"axis": "ioc"})
    assert [(r.kind, r.where) for r in report.refusals] == [
        ("manifest", "odd-bundle.devices.board.suggested_services.prefix")
    ]


@pytest.mark.parametrize(
    ("device", "valid"),
    [
        ({"plugin_name": "mock-bundle", "plugin_id": "mock-stage", "axis": 5}, False),
        ({"plugin_name": "mock-bundle", "plugin_id": "mock-stage", "speed": 1}, False),
        ({"plugin_name": "nope", "plugin_id": "x", "speed": 1}, True),
        ({"speed": 1}, True),
    ],
    ids=["wrong-type", "key-not-taken", "no-installed-class", "no-plugin-keys"],
)
def test_an_entry_is_held_to_the_class_its_plugin_keys_name(
    mock_plugin: None, device: dict[str, object], valid: bool
) -> None:
    """Check an entry against the class its plugin keys name, and leave open one naming no installed class."""
    schema = describe_report().json_schema
    assert Draft202012Validator(schema).is_valid({"devices": {"d": device}}) is valid


def test_the_whole_file_schema_accepts_a_session_file_of_this_environment(
    mock_plugin: None,
) -> None:
    """Accept the mock session file, which names installed classes, against the whole-file schema."""
    session = yaml.safe_load(
        (CONFIGS / "mock_session.yaml").read_text(encoding="utf-8")
    )
    Draft202012Validator(describe_report().json_schema).validate(session)


def test_a_class_schema_holds_every_key_its_entry_model_takes(
    mock_plugin: None,
) -> None:
    """Give each class's definition every key the session-file model of its group takes."""
    report = describe_report()
    for record in report.components:
        if record.definition is not None:
            keys = ENTRY_MODELS[record.group].model_json_schema(by_alias=True)
            definition = report.json_schema["$defs"][record.definition]
            assert set(keys["properties"]) <= set(definition["properties"])


def test_a_class_named_like_a_session_file_entry_keeps_its_own_definition(
    mock_plugin: None,
) -> None:
    """Hold an entry of a class named `Presenter` to its own schema, beside the session file's `PresenterEntry`."""
    schema = describe_report().json_schema
    clashing = {"plugin_name": "mock-bundle", "plugin_id": "clashing", "gain": "high"}
    assert not Draft202012Validator(schema).is_valid({"presenters": {"p": clashing}})
    Draft202012Validator(schema).validate(
        {"presenters": {"p": {**clashing, "gain": 2.0}}}
    )
    other = {"plugin_name": "nope", "plugin_id": "x", "anything": 1}
    Draft202012Validator(schema).validate({"presenters": {"p": other}})


def test_two_entries_naming_one_class_share_its_definition(mock_plugin: None) -> None:
    """Give two entries naming the same class one definition, which holds each to that class."""
    report = describe_report()
    served = {"plugin_name": "mock-bundle", "plugin_id": "served", "prefix": "X:"}

    assert (
        record_of(report, "served").definition
        == record_of(report, "prefixed").definition
    )
    Draft202012Validator(report.json_schema).validate({"devices": {"d": served}})
    assert not Draft202012Validator(report.json_schema).is_valid(
        {"devices": {"d": {**served, "gain": 1}}}
    )


def test_two_classes_of_one_name_keep_a_definition_each(mock_plugin: None) -> None:
    """Hold an entry to its own class when another module has a class of the same name and keys, which takes any keyword."""
    report = describe_report()
    schema = Draft202012Validator(report.json_schema)
    extra = {"prefix": "X:", "extra": 2}

    assert (
        record_of(report, "twin").definition != record_of(report, "prefixed").definition
    )
    assert schema.is_valid(
        {"devices": {"d": {"plugin_name": "mock-bundle", "plugin_id": "twin", **extra}}}
    )
    assert not schema.is_valid(
        {
            "devices": {
                "d": {"plugin_name": "mock-bundle", "plugin_id": "prefixed", **extra}
            }
        }
    )
