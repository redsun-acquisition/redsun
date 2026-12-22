"""Tests for checking a session file without building it."""

from __future__ import annotations

import importlib.util
import json
import sys
from contextlib import contextmanager
from importlib.metadata import EntryPoint
from typing import TYPE_CHECKING, Any
from unittest import mock

import pytest

from redsun._check import check_report

if TYPE_CHECKING:
    from collections.abc import Generator
    from pathlib import Path

    from redsun._reports import CheckReport

BUNDLE = {"plugin_name": "mock-bundle"}
"""The plugin every entry below names, as `mock_plugin` installs it."""


@pytest.fixture
def an_old_plugin(tmp_path: Path) -> Generator[None, None, None]:
    """Install only the plugin `old-bundle`, whose manifest is written for `schema_version` 2."""
    with installed_alone(tmp_path, "old-bundle", "schema_version: 2\n"):
        yield


@contextmanager
def installed_alone(
    folder: Path, name: str, manifest: str
) -> Generator[None, None, None]:
    """Install *name* as the only plugin, with *manifest* written in *folder*."""
    (folder / "redsun.yaml").write_text(manifest)
    entry = mock.Mock(spec=EntryPoint)
    entry.name, entry.value, entry.dist = name, "redsun.yaml", None
    with (
        mock.patch("redsun._manifest.entry_points", return_value=[entry]),
        mock.patch("redsun._manifest.files", return_value=folder),
    ):
        yield


def records(report: CheckReport) -> dict[str, str]:
    """Return each component's status by name."""
    return {component.name: component.status for component in report.components}


def lookups(report: CheckReport) -> dict[str, str]:
    """Return each lookup's status by name."""
    return {lookup.name: lookup.status for lookup in report.lookups}


def test_a_device_linking_no_suggested_service_passes(mock_plugin: None) -> None:
    """Pass a device that links none of the services its plugin suggests."""
    report = check_report(
        [
            {
                "session": "s",
                "services": {"ioc": {**BUNDLE, "plugin_id": "stand-in"}},
                "devices": {"d": {**BUNDLE, "plugin_id": "served-stage"}},
            }
        ]
    )

    [device] = [c for c in report.components if c.name == "d"]
    assert device.status == "passed" and device.reason is None


@pytest.mark.parametrize(
    ("entry", "status", "reason"),
    [({}, "failed", "missing 'prefix'"), ({"service": "ioc"}, "passed", None)],
    ids=["nothing", "service"],
)
def test_a_device_missing_the_keyword_its_service_fills_fails(
    mock_plugin: None, entry: dict[str, Any], status: str, reason: str | None
) -> None:
    """Fail a device given neither the keyword nor a service filling it, and pass one linking the service."""
    report = check_report(
        [
            {
                "session": "s",
                "services": {"ioc": {**BUNDLE, "plugin_id": "stand-in"}},
                "devices": {"d": {**BUNDLE, "plugin_id": "served", **entry}},
            }
        ]
    )

    [device] = [c for c in report.components if c.name == "d"]
    assert (device.status, device.reason) == (status, reason)


def test_a_check_records_each_component_and_lookup(mock_plugin: None) -> None:
    """Record what each entry and each name of two merged sources would give."""
    base: dict[str, Any] = {
        "session": "s",
        "presenters": {
            "m": {**BUNDLE, "plugin_id": "mock-late"},
            "ghost": {"plugin_name": "nope", "plugin_id": "x"},
            "fast": {**BUNDLE, "plugin_id": "mock-motor", "speed": 3},
            "pooled": {**BUNDLE, "plugin_id": "mock-motor", "workers": 2},
        },
        "views": {"v": {**BUNDLE, "plugin_id": "mock-motor-view", "title": "Motor"}},
        "services": {"ioc": {"plugin_name": "nope", "plugin_id": "x"}},
        "wiring": {
            "m2.sig_moved": "v.refresh",
            "m2.sig_unknown": ["v.refresh", "v.clear"],
        },
        "pairs": [["m2", "v"], ["m2", "nobody"]],
    }
    base["presenters"]["m2"] = {**BUNDLE, "plugin_id": "mock-late"}
    overlay = {"presenters": {"m2": {**BUNDLE, "plugin_id": "mock-motor"}}}

    report = check_report([base, overlay])

    assert records(report) == {
        "m": "passed",
        "ghost": "failed",
        "fast": "failed",
        "pooled": "undecided",
        "m2": "undecided",
        "v": "passed",
        "ioc": "failed",
    }
    assert lookups(report) == {
        "m2.sig_moved -> v.refresh": "passed",
        "m2.sig_unknown -> v.refresh": "undecided",
        "m2.sig_unknown -> v.clear": "undecided",
        "m2 <-> v": "passed",
        "m2 <-> nobody": "failed",
    }
    [m2] = [c for c in report.components if c.name == "m2"]
    assert m2.class_path == "mock_bundle.presenters:MockMotorPresenter"
    [fast] = [c for c in report.components if c.name == "fast"]
    assert fast.reason is not None and "speed" in fast.reason
    assert report.refusals == []


def test_a_check_report_holds_four_keys(mock_plugin: None) -> None:
    """Print the version, the refusals, the components and the lookups, and nothing else."""
    report = json.loads(check_report([{"session": "s"}]).to_json())

    assert set(report) == {"redsun_version", "refusals", "components", "lookups"}


@pytest.mark.parametrize(
    ("config", "kind"),
    [
        ({"devices": {}}, "session"),
        ({"session": "s", "frontend": "nowhere"}, "session"),
        (
            {
                "session": "s",
                "presenters": {"p": {**BUNDLE, "plugin_id": "mock-late", "workers": 0}},
            },
            "value",
        ),
        (
            {
                "session": "s",
                "presenters": {"motor_view": {**BUNDLE, "plugin_id": "mock-late"}},
                "stacks": {"motor": {**BUNDLE, "plugin_id": "mock-motor"}},
            },
            "session",
        ),
    ],
    ids=[
        "no session name",
        "unknown frontend",
        "bad value",
        "stack half named like a component",
    ],
)
def test_what_stops_a_check(
    mock_plugin: None, config: dict[str, Any], kind: str
) -> None:
    """Report one refusal, with no code, and no records for a file that cannot be read at all."""
    report = check_report([config])

    assert [(refusal.kind, refusal.code) for refusal in report.refusals] == [
        (kind, None)
    ]
    assert report.components == []
    assert report.lookups == []


def test_a_catalog_without_tiled_stops_a_check(
    mock_plugin: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Report a catalog the installed packages cannot serve as a session refusal."""
    find_spec = importlib.util.find_spec
    monkeypatch.setattr(
        "importlib.util.find_spec",
        lambda name, *args: None if name == "tiled" else find_spec(name, *args),
    )

    report = check_report([{"session": "s", "storage": {"catalog": {}}}])

    [refusal] = report.refusals
    assert refusal.kind == "session"
    assert "'tiled'" in refusal.message


def test_a_file_that_is_not_yaml_stops_a_check(tmp_path: Path) -> None:
    """Report a file that cannot be parsed as a session refusal."""
    broken = tmp_path / "session.yaml"
    broken.write_text("session: s\ndevices: {\n")

    report = check_report([broken])

    [refusal] = report.refusals
    assert refusal.kind == "session"


def test_a_device_naming_an_undeclared_service_fails(mock_plugin: None) -> None:
    """Fail a device whose entry names a service the session does not declare."""
    report = check_report(
        [
            {
                "session": "s",
                "devices": {
                    "stage": {
                        **BUNDLE,
                        "plugin_id": "mock-stage",
                        "services": {"axis": "nowhere"},
                    }
                },
            }
        ]
    )

    [stage] = report.components
    assert stage.status == "failed"
    assert stage.reason is not None and "'nowhere'" in stage.reason


def test_a_stack_whose_plugin_does_not_resolve_is_one_record(mock_plugin: None) -> None:
    """Record an unresolved stack once, under stacks, with its plugin keys."""
    report = check_report(
        [{"session": "s", "stacks": {"st": {"plugin_name": "nope", "plugin_id": "x"}}}]
    )

    assert [(c.name, c.group, c.plugin_name, c.status) for c in report.components] == [
        ("st", "stacks", "nope", "failed")
    ]


def test_a_check_records_each_provider(mock_plugin: None) -> None:
    """Pass a provider whose plugin resolves, and fail one whose plugin does not."""
    report = check_report(
        [
            {
                "session": "s",
                "providers": {
                    "shared": {**BUNDLE, "plugin_id": "mock-services"},
                    "lost": {"plugin_name": "nope", "plugin_id": "x"},
                },
            }
        ]
    )

    providers = {c.name: c.status for c in report.components if c.group == "providers"}
    assert providers == {"shared": "passed", "lost": "failed"}


def test_a_file_for_a_frontend_not_installed_stops_a_check(
    mock_plugin: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Report a frontend whose packages are missing as a session refusal, naming the extra."""
    monkeypatch.setitem(sys.modules, "redsun.qt", None)

    report = check_report([{"session": "s", "frontend": "qt"}])

    [refusal] = report.refusals
    assert (refusal.kind, refusal.code) == ("session", "frontend-unusable")
    assert "'pyqt'" in refusal.message


@pytest.mark.parametrize(
    "error",
    [AttributeError("no NoSuchSession"), RuntimeError("broken"), ValueError("QT_API")],
    ids=lambda error: type(error).__name__,
)
def test_a_frontend_that_fails_to_load_stops_a_check(error: Exception) -> None:
    """Report a registered frontend as unusable whatever error loading it raises, with no advice to install it."""
    entry_point = mock.Mock(spec=EntryPoint)
    entry_point.load.side_effect = error

    with mock.patch(
        "redsun.session._base.frontends", return_value={"broken": entry_point}
    ):
        report = check_report([{"session": "s", "frontend": "broken"}])

    [refusal] = report.refusals
    assert (refusal.kind, refusal.code) == ("session", "frontend-unusable")
    assert str(error) in refusal.message
    assert "Install" not in refusal.message


@pytest.mark.parametrize(
    "written",
    [
        {"session": "s", "frontend": "later"},
        {"session": "s", "frontend": {"name": "qt"}},
        {"name": "s"},
    ],
    ids=["unknown frontend", "frontend of another shape", "session key renamed"],
)
def test_a_file_of_another_format_is_refused_by_its_version(
    written: dict[str, Any],
) -> None:
    """Refuse a file of a format this redsun does not read by its version, before a key that format writes otherwise."""
    report = check_report([{"schema_version": 2, **written}])

    assert [(r.kind, r.where, r.code) for r in report.refusals] == [
        ("value", "schema_version", "schema-version-unsupported")
    ]


def test_a_skipped_manifest_is_a_refusal_of_the_check(
    a_bad_plugin_beside_a_good_one: None,
) -> None:
    """Report a manifest discovery skipped, as `redsun plugins` does."""
    report = check_report([{"session": "s"}])

    assert [(p.kind, p.where) for p in report.refusals] == [("manifest", "bad-bundle")]


def test_a_version_this_redsun_does_not_read_carries_its_code(
    an_old_plugin: None,
) -> None:
    """Give the refusal of a session file or a manifest of another format the code `schema-version-unsupported`."""
    report = check_report([{"session": "s", "schema_version": 2}])

    assert {(r.kind, r.code) for r in report.refusals} == {
        ("manifest", "schema-version-unsupported"),
        ("value", "schema-version-unsupported"),
    }


@pytest.mark.parametrize(
    ("written", "value"),
    [('"1"', "1"), ("1.5", 1.5), ("true", True)],
    ids=["string", "fraction", "boolean"],
)
def test_a_version_that_is_no_whole_number_carries_no_code(
    tmp_path: Path, written: str, value: object
) -> None:
    """Give no code to the refusal of a `schema_version` that is no whole number, in a manifest or a session file."""
    with installed_alone(tmp_path, "odd-bundle", f"schema_version: {written}\n"):
        report = check_report([{"session": "s", "schema_version": value}])

    assert {(r.kind, r.code) for r in report.refusals} == {
        ("manifest", None),
        ("value", None),
    }


def test_a_listed_class_that_cannot_be_imported_carries_no_code(tmp_path: Path) -> None:
    """Give no code to a component whose plugin lists a class that cannot be imported."""
    entry = {"plugin_name": "odd-bundle", "plugin_id": "broken"}
    with installed_alone(
        tmp_path, "odd-bundle", "devices:\n  broken: nowhere_at_all:Thing\n"
    ):
        report = check_report([{"session": "s", "devices": {"d": entry}}])

    [device] = [c for c in report.components if c.name == "d"]
    assert (device.status, device.code) == ("failed", None)
    assert device.reason is not None and device.reason.startswith("cannot import")


@pytest.mark.parametrize(
    ("section", "name", "code"),
    [
        (
            {"devices": {"d": {"plugin_name": "nope", "plugin_id": "x"}}},
            "d",
            "plugin-not-found",
        ),
        (
            {"devices": {"d": {**BUNDLE, "plugin_id": "absent"}}},
            "d",
            "plugin-not-found",
        ),
        (
            {"devices": {"d": {**BUNDLE, "plugin_id": "prefixed"}}},
            "d",
            "keyword-missing",
        ),
        (
            {"presenters": {"p": {**BUNDLE, "plugin_id": "labelled"}}},
            "p",
            "keyword-missing",
        ),
        (
            {"devices": {"d": {**BUNDLE, "plugin_id": "mock-stage", "speed": 1}}},
            "d",
            "key-not-taken",
        ),
        (
            {"services": {"s": {"plugin_name": "nope", "plugin_id": "x"}}},
            "s",
            "plugin-not-found",
        ),
        (
            {"providers": {"v": {**BUNDLE, "plugin_id": "absent"}}},
            "v",
            "plugin-not-found",
        ),
        (
            {"stacks": {"st": {"plugin_name": "nope", "plugin_id": "x"}}},
            "st",
            "plugin-not-found",
        ),
    ],
    ids=[
        "plugin",
        "plugin-id",
        "device-keyword",
        "presenter-keyword",
        "key",
        "service",
        "provider",
        "stack",
    ],
)
def test_a_failed_component_names_its_cause(
    mock_plugin: None, section: dict[str, Any], name: str, code: str
) -> None:
    """Give a failed component the code of its cause."""
    report = check_report([{"session": "s", **section}])
    assert [c.code for c in report.components if c.name == name] == [code]


def test_a_plugin_whose_manifest_was_skipped_is_not_missing(
    an_old_plugin: None,
) -> None:
    """Give no code to a component whose plugin is installed but whose manifest was skipped."""
    report = check_report(
        [
            {
                "session": "s",
                "devices": {"d": {"plugin_name": "old-bundle", "plugin_id": "m"}},
            }
        ]
    )

    [device] = [c for c in report.components if c.name == "d"]
    assert (device.status, device.code) == ("failed", None)


def test_a_check_writes_nothing(mock_plugin: None, tmp_path: Path) -> None:
    """Leave the folders a session writes its logs, data and settings to untouched."""
    check_report(
        [{"session": "s", "presenters": {"m": {**BUNDLE, "plugin_id": "mock-late"}}}]
    )

    assert list(tmp_path.iterdir()) == []


@pytest.mark.qt
def test_a_check_of_a_qt_file_records_hooks_and_layout_names(mock_plugin: None) -> None:
    """Record a hook provider that fails and a layout name no view answers to."""
    report = check_report(
        [
            {
                "session": "s",
                "frontend": "qt",
                "views": {
                    "v": {**BUNDLE, "plugin_id": "mock-motor-view"},
                    "docked": {
                        **BUNDLE,
                        "plugin_id": "panel",
                        "placement": "right",
                        "title": "Panel",
                    },
                    "refused": {
                        **BUNDLE,
                        "plugin_id": "mock-motor-view",
                        "placement": "nowhere",
                    },
                },
                "hooks": {
                    "configure_application": {
                        "provider": "mock_bundle.hooks:MockStyle",
                        "kwargs": {"nonsense": 1},
                    }
                },
                "layout": {"regions": {"left": "ghost", "right": "refused"}},
            }
        ]
    )

    [hook] = [c for c in report.components if c.group == "hooks"]
    assert hook.status == "failed"
    assert lookups(report)["ghost"] == "failed"
    [docked] = [c for c in report.components if c.name == "docked"]
    assert docked.status == "passed"
    [refused] = [lookup for lookup in report.lookups if lookup.name == "refused"]
    assert refused.reason == "view 'refused' would not be built"


def test_a_check_validates_constructor_values(mock_plugin: None) -> None:
    """Report a value outside its limits, and decide the status of missing keys."""
    report = check_report(
        [
            {
                "session": "s",
                "devices": {
                    "bare": {**BUNDLE, "plugin_id": "prefixed"},
                    "served": {
                        **BUNDLE,
                        "plugin_id": "prefixed",
                        "services": {"prefix": "ioc"},
                    },
                },
                "services": {"ioc": {**BUNDLE, "plugin_id": "stand-in"}},
                "presenters": {"d": {**BUNDLE, "plugin_id": "limited", "step": 0}},
            }
        ]
    )

    assert records(report)["bare"] == "failed"
    assert records(report)["served"] == "passed"
    assert records(report)["d"] == "undecided"
    assert [(p.kind, p.where) for p in report.refusals] == [
        ("value", "presenters.d.step")
    ]


def test_a_presenter_missing_a_plain_key_stops_the_build(mock_plugin: None) -> None:
    """Report a `session` refusal for a presenter missing a `str` key, and pass one missing an optional key."""
    report = check_report(
        [
            {
                "session": "s",
                "presenters": {
                    "p": {**BUNDLE, "plugin_id": "labelled"},
                    "q": {**BUNDLE, "plugin_id": "labelled", "label": "x"},
                },
            }
        ]
    )

    assert records(report) == {"p": "failed", "q": "passed"}
    [refusal] = report.refusals
    assert (refusal.kind, refusal.where) == ("session", "presenters.p")
    assert refusal.code == "keyword-missing"
    assert "'label' (str)" in refusal.message


def test_a_missing_model_type_key_names_its_type(mock_plugin: None) -> None:
    """Name the type a provider would have to share for a presenter's missing model-type key."""
    report = check_report(
        [{"session": "s", "presenters": {"p": {**BUNDLE, "plugin_id": "limited"}}}]
    )

    [p] = [c for c in report.components if c.name == "p"]
    assert p.status == "undecided"
    assert p.reason == (
        "the session fills 'calibration' only if something provides "
        "mock_bundle.described.Calibration, and the build stops otherwise"
    )


def test_a_device_is_checked_as_given_nothing_by_type(mock_plugin: None) -> None:
    """Fail a device missing a model-type key, and one asking for what no file gives."""
    report = check_report(
        [
            {
                "session": "s",
                "devices": {
                    "c": {**BUNDLE, "plugin_id": "calibrated", "prefix": "X:"},
                    "m": {**BUNDLE, "plugin_id": "mapped", "prefix": "X:"},
                },
            }
        ]
    )

    reasons = {c.name: (c.status, c.reason) for c in report.components}
    assert reasons["c"] == ("failed", "missing 'calibration'")
    status, reason = reasons["m"]
    assert status == "failed" and reason is not None and "'devices'" in reason
    assert report.refusals == []


@pytest.mark.parametrize("key", ["maybe", "later"])
def test_a_service_prefix_for_a_model_key_is_a_value_refusal(
    mock_plugin: None, key: str
) -> None:
    """Refuse a service's prefix mapped to a device key whose type is a model, and keep the device passed."""
    device = {
        **BUNDLE,
        "plugin_id": "modelled",
        "prefix": "X:",
        "maybe": None,
        "later": 1.0,
    }
    del device[key]
    report = check_report(
        [
            {
                "session": "s",
                "services": {"ioc": {**BUNDLE, "plugin_id": "stand-in"}},
                "devices": {"d": {**device, "services": {key: "ioc"}}},
            }
        ]
    )

    assert [(r.kind, r.where) for r in report.refusals] == [
        ("value", f"devices.d.services.{key}")
    ]
    assert records(report)["d"] == "passed"


def test_a_value_refusal_points_at_the_key_written(mock_plugin: None) -> None:
    """Point a stack half's value refusal at its stack and role, and report a model value missing a field."""
    report = check_report(
        [
            {
                "session": "s",
                "stacks": {
                    "st": {
                        **BUNDLE,
                        "plugin_id": "mock-motor",
                        "presenter": {"step": "abc"},
                    }
                },
                "presenters": {
                    "d": {**BUNDLE, "plugin_id": "limited", "calibration": {}}
                },
            }
        ]
    )

    assert sorted((p.kind, p.where) for p in report.refusals) == [
        ("value", "presenters.d.calibration.offset"),
        ("value", "stacks.st.presenter.step"),
    ]
    assert records(report)["d"] == "passed"


def test_a_value_the_file_cannot_write_as_its_type_is_refused(
    mock_plugin: None,
) -> None:
    """Refuse a string for a number or a flag, which the constructor would receive unchanged."""
    report = check_report(
        [
            {
                "session": "s",
                "presenters": {
                    "d": {**BUNDLE, "plugin_id": "limited", "step": "5"},
                    "q": {**BUNDLE, "plugin_id": "labelled", "label": "x", "note": 3},
                },
            }
        ]
    )

    assert sorted((p.kind, p.where) for p in report.refusals) == [
        ("value", "presenters.d.step"),
        ("value", "presenters.q.note"),
    ]


def test_a_key_a_provider_shares_is_undecided(mock_plugin: None) -> None:
    """Leave undecided a presenter missing a key a declared provider shares, and fail it without one."""
    rooted = {"presenters": {"r": {**BUNDLE, "plugin_id": "rooted"}}}
    shared = check_report(
        [
            {
                "session": "s",
                **rooted,
                "providers": {"root": {**BUNDLE, "plugin_id": "root"}},
            }
        ]
    )
    alone = check_report([{"session": "s", **rooted}])

    assert records(shared)["r"] == "undecided"
    assert shared.refusals == []
    assert records(alone)["r"] == "failed"
    assert [p.kind for p in alone.refusals] == ["session"]


def test_an_annotation_that_cannot_be_read_fails_the_component(
    mock_plugin: None,
) -> None:
    """Fail a presenter whose annotation raises when evaluated, without stopping the check."""
    report = check_report(
        [{"session": "s", "presenters": {"u": {**BUNDLE, "plugin_id": "unreadable"}}}]
    )

    assert records(report)["u"] == "failed"


@pytest.mark.parametrize(
    ("plugin_id", "entry"),
    [
        ("prefixed", {"services": None}),
        ("prefixed", {"service": None}),
        ("prefixed", {"service": "ioc", "prefix": "X:"}),
        ("prefixed", {"service": "ioc", "services": {"prefix": "ioc"}}),
        ("prefixed", {"prefix": "X:", "services": {"prefix": "ioc"}}),
        ("mock-stage", {"axis": "Y", "services": {"axis": "ioc"}}),
        ("mock-stage", {"service": "ioc"}),
    ],
    ids=[
        "services-null",
        "service-null",
        "service-and-prefix",
        "service-and-services",
        "prefix-both-ways",
        "optional-both-ways",
        "service-without-prefix",
    ],
)
def test_check_fails_a_device_entry_the_build_refuses(
    mock_plugin: None, plugin_id: str, entry: dict[str, object]
) -> None:
    """Fail each device entry the build refuses, or refuse its session."""
    report = check_report(
        [
            {
                "session": "s",
                "services": {"ioc": {**BUNDLE, "plugin_id": "stand-in"}},
                "devices": {"d": {**BUNDLE, "plugin_id": plugin_id, **entry}},
            }
        ]
    )

    failed = [c.name for c in report.components if c.status == "failed"]
    refused = [(r.kind, "device 'd'" in r.message) for r in report.refusals]
    assert failed == ["d"] or refused == [("session", True)]


def test_a_suggestion_its_manifest_does_not_list_passes_a_check(
    a_plugin_suggesting_an_unlisted_service: None,
) -> None:
    """Pass a device whose manifest suggests a service it does not list, since the build never reads the suggestion."""
    report = check_report(
        [
            {
                "session": "s",
                "devices": {
                    "b": {
                        "plugin_name": "odd-bundle",
                        "plugin_id": "board",
                        "prefix": "X:",
                    }
                },
            }
        ]
    )

    assert report.refusals == []
    assert [c.status for c in report.components] == ["passed"]
