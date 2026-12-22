"""Tests for the example session and the `redsun` command that runs it."""

from __future__ import annotations

import json
import logging
import os
import stat
import subprocess
import sys
from importlib.metadata import EntryPoint
from importlib.util import find_spec
from pathlib import Path
from typing import TYPE_CHECKING, Any
from unittest import mock

import pytest
from jsonschema import Draft202012Validator
from qtpy import API
from qtpy.QtWidgets import QTabWidget

from redsun import __version__
from redsun._cli import main, styles
from redsun._reports import CheckReport
from redsun.errors import BuildError, HookError, ShutdownError
from redsun.examples import ExampleApp, example_config
from redsun.examples._devices import Axis, Plans
from redsun.qt import QtHook, QtSession
from redsun.qt.styles import qlementine
from redsun.session._factories import parameters_of
from tests.sdk.helpers import kept_under

if TYPE_CHECKING:
    from collections.abc import Generator

    from qtpy.QtWidgets import QApplication

    from redsun.testing import BuildSession

needs_qlementine = pytest.mark.skipif(
    find_spec(qlementine.MODULES[API]) is None,
    reason=f"needs the {qlementine.EXTRAS[API]} dependency group",
)

STYLES = [
    pytest.param(name, marks=needs_qlementine) if name == "qlementine" else name
    for name in styles()
]

WITHOUT_QT = """
import sys

sys.modules["qtpy"] = None
from redsun._cli import main

sys.exit(main([]))
"""

BESIDE_A_BAD_PLUGIN = """
import sys
from importlib.metadata import EntryPoint
from pathlib import Path
from unittest import mock

from redsun._cli import main

bad, good = Path(sys.argv[1]), Path(sys.argv[2])
entries = []
for name in ("mock-bundle", "bad-bundle"):
    entry = mock.Mock(spec=EntryPoint)
    entry.name = name
    entry.value = "redsun.yaml"
    entry.dist = None
    entries.append(entry)
with (
    mock.patch("redsun._manifest.entry_points", return_value=entries),
    mock.patch(
        "redsun._manifest.files",
        side_effect=lambda package: bad if package == "bad_bundle" else good,
    ),
):
    sys.exit(main(sys.argv[3:]))
"""

LAUNCHABLE = Path(__file__).parent / "launchable"

MOCK_BUNDLE = LAUNCHABLE / "mock_bundle"

CONFIGS = Path(__file__).parent / "configs"


@pytest.fixture
def a_plugin_with_services_only(tmp_path: Path) -> Generator[None, None, None]:
    """Present a plugin whose manifest lists a service and no component."""
    (tmp_path / "redsun.yaml").write_text(
        "services:\n  ioc:\n    module: mock_pkg.service.stand_in\n"
    )
    entry = mock.Mock(spec=EntryPoint)
    entry.name = "services-only"
    entry.value = "redsun.yaml"
    entry.dist = None
    with (
        mock.patch("redsun._manifest.entry_points", return_value=[entry]),
        mock.patch("redsun._manifest.files", side_effect=lambda _: tmp_path),
    ):
        yield


@pytest.mark.qt
@pytest.mark.parametrize("style", [None, *STYLES])
def test_the_example_builds_every_component_under_each_style(
    style: str | None,
    qapp: QApplication,
    build: BuildSession,
    tmp_path: Path,
    unstyled: None,
) -> None:
    """Build the example whole and with every port connected, with the style named installed."""
    config = {**example_config(style), "storage": {"base_dir": str(tmp_path)}}

    session = build(ExampleApp, config)

    installed = session.hooks[QtHook.CONFIGURE_APPLICATION]
    assert len(installed) == (0 if style is None else 1)
    assert not session.unconnected
    assert list(session.acquisition.plans) == ["walk"]
    assert {box: set(rows) for box, rows in session.positioner.axes.items()} == {
        "stage": {"x", "y"},
        "focus": {"focus"},
    }


@pytest.mark.qt
def test_the_example_shows_its_logs_as_a_tab_of_the_centre(
    qapp: QApplication, build: BuildSession, tmp_path: Path
) -> None:
    """Put the log view in the centre of the window as a tab, and dock the other views."""
    session = build(ExampleApp, {"storage": {"base_dir": str(tmp_path)}})

    centre = session.main_window.centralWidget()

    assert isinstance(centre, QTabWidget)
    assert [centre.tabText(index) for index in range(centre.count())] == ["logs"]


def test_the_plan_locks_its_motor_and_pauses_after_each_move() -> None:
    """Lock the motor for the whole walk and pause after each move, so a run lasts long enough to pause or stop."""
    walk = Plans("plans").walk(Axis(name="focus"), steps=2)

    commands = [message.command for message in walk]

    assert commands[0] == "lock"
    assert commands.count("set") == 2
    assert commands.count("sleep") == 2
    assert commands[-1] == "unlock"


@pytest.mark.qt
@pytest.mark.parametrize(
    ("arguments", "installed"),
    [(["--example"], []), (["--example", "napari"], ["NapariStyle"])],
    ids=["platform", "napari"],
)
def test_the_command_runs_the_example_in_the_style_named(
    arguments: list[str], installed: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Run the example with the style the command names installed, and with none for no name."""
    ran: list[list[str]] = []

    def record(session: ExampleApp) -> None:
        providers = session.hooks[QtHook.CONFIGURE_APPLICATION]
        ran.append([type(provider).__name__ for provider in providers])
        # as the real `run` ends: with the exit code of the event loop
        raise SystemExit(0)

    monkeypatch.setattr(ExampleApp, "run", record)

    with pytest.raises(SystemExit) as exited:
        main(arguments)

    assert exited.value.code == 0
    assert ran == [installed]


def test_an_unknown_style_is_refused(capsys: pytest.CaptureFixture[str]) -> None:
    """Refuse a style that does not exist, listing the ones that do."""
    with pytest.raises(SystemExit) as exited:
        main(["--example", "no-such-style"])

    assert exited.value.code == 2
    assert "no style named 'no-such-style'; choose from napari, qlementine" in (
        capsys.readouterr().err
    )


def test_no_argument_prints_the_help(capsys: pytest.CaptureFixture[str]) -> None:
    """Print the help, listing the commands, when the command is given nothing to do."""
    assert main([]) == 0

    printed = capsys.readouterr().out
    for named in ("--example", "plugins", "describe", "check", "run"):
        assert named in printed


def test_the_version_option_prints_the_installed_version(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Print the version of the installed package and succeed."""
    with pytest.raises(SystemExit) as exited:
        main(["--version"])

    assert exited.value.code == 0
    assert capsys.readouterr().out.strip() == __version__


def test_plugins_reports_what_each_installed_plugin_offers(
    mock_plugin: None, capsys: pytest.CaptureFixture[str]
) -> None:
    """Name each installed plugin with its distribution, its version and the entries of its manifest."""
    assert main(["plugins"]) == 0

    report = json.loads(capsys.readouterr().out)
    assert report["redsun_version"] == __version__
    assert "format" not in report and "redsun" not in report
    assert report["refusals"] == []
    [plugin] = report["plugins"]
    assert plugin["plugin_name"] == "mock-bundle"
    assert plugin["distribution"] == "mock-bundle-dist"
    assert plugin["version"] == "1.2.3"
    assert {
        "group": "devices",
        "plugin_id": "mock-stage",
        "class": "mock_bundle.devices:MockStage",
    } in plugin["entries"]
    assert {
        "group": "services",
        "plugin_id": "stand-in",
        "module": "mock_pkg.service.stand_in",
    } in plugin["entries"]


def test_plugins_reports_a_skipped_manifest_beside_the_ones_that_loaded(
    a_bad_plugin_beside_a_good_one: None, capsys: pytest.CaptureFixture[str]
) -> None:
    """Report a plugin whose manifest is invalid as a refusal, and still list the others."""
    assert main(["plugins"]) == 0

    report = json.loads(capsys.readouterr().out)
    assert [plugin["plugin_name"] for plugin in report["plugins"]] == ["mock-bundle"]
    [refusal] = report["refusals"]
    assert refusal["kind"] == "manifest"
    assert refusal["where"] == "bad-bundle"
    assert "widgets: Extra inputs are not permitted" in refusal["message"]


def test_plugins_lists_a_plugin_whose_distribution_cannot_be_read(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """List a plugin without its distribution when the metadata of that distribution cannot be read."""
    entry = mock.Mock(spec=EntryPoint)
    entry.name = "mock-bundle"
    entry.value = "redsun.yaml"
    entry.dist = mock.Mock()
    type(entry.dist).name = mock.PropertyMock(side_effect=KeyError("Name"))

    with (
        mock.patch("redsun._manifest.entry_points", return_value=[entry]),
        mock.patch("redsun._manifest.files", return_value=MOCK_BUNDLE),
    ):
        assert main(["plugins"]) == 0

    [plugin] = json.loads(capsys.readouterr().out)["plugins"]
    assert plugin["plugin_name"] == "mock-bundle"
    assert "distribution" not in plugin


def test_plugins_reports_each_registered_frontend(
    mock_plugin: None, capsys: pytest.CaptureFixture[str]
) -> None:
    """List each frontend registered under `redsun.frontends`, passed when it imports."""
    assert main(["plugins"]) == 0
    frontends = json.loads(capsys.readouterr().out)["frontends"]
    assert {"name": "qt", "status": "passed"} in frontends


def test_plugins_reports_a_suggestion_its_manifest_does_not_list(
    a_plugin_suggesting_an_unlisted_service: None, capsys: pytest.CaptureFixture[str]
) -> None:
    """Refuse a suggestion of a service the manifest does not list, and still list the plugin."""
    assert main(["plugins"]) == 0

    report = json.loads(capsys.readouterr().out)
    assert [p["plugin_name"] for p in report["plugins"]] == ["odd-bundle"]
    assert report["refusals"] == [
        {
            "kind": "manifest",
            "where": "odd-bundle.devices.board.suggested_services.prefix",
            "message": "device 'board' suggests service 'gone', which services does not list",
        }
    ]


def test_plugins_without_a_qt_binding_reports_qt_failed(
    mock_plugin: None,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Report `qt` failed with the import error when Qt cannot be imported, and still list the plugins."""
    monkeypatch.setitem(sys.modules, "redsun.qt", None)

    assert main(["plugins"]) == 0
    report = json.loads(capsys.readouterr().out)
    [qt] = [f for f in report["frontends"] if f["name"] == "qt"]
    assert qt["status"] == "failed" and qt["reason"].startswith("cannot be imported: ")
    assert [p["plugin_name"] for p in report["plugins"]] == ["mock-bundle"]


@pytest.mark.parametrize(
    "error",
    [AttributeError("no NoSuchSession"), RuntimeError("broken"), ValueError("QT_API")],
    ids=lambda error: type(error).__name__,
)
def test_plugins_reports_a_frontend_that_fails_to_load_as_failed(
    error: Exception, mock_plugin: None, capsys: pytest.CaptureFixture[str]
) -> None:
    """Report a frontend failed, and still exit 0, when loading it raises a missing name, a broken binding or a bad `QT_API`."""
    entry_point = mock.Mock(spec=EntryPoint)
    entry_point.load.side_effect = error

    with mock.patch("redsun._reports.frontends", return_value={"broken": entry_point}):
        assert main(["plugins"]) == 0

    [broken] = json.loads(capsys.readouterr().out)["frontends"]
    assert broken == {
        "name": "broken",
        "status": "failed",
        "reason": f"cannot be imported: {error}",
    }


def test_plugins_keeps_what_a_frontend_prints_on_import_out_of_its_report(
    mock_plugin: None, capsys: pytest.CaptureFixture[str]
) -> None:
    """Send what a frontend prints while it loads to standard error, so standard output stays the report."""
    entry_point = mock.Mock(spec=EntryPoint)
    entry_point.load.side_effect = lambda: print("a warning from the binding")

    with mock.patch("redsun._reports.frontends", return_value={"noisy": entry_point}):
        assert main(["plugins"]) == 0

    printed = capsys.readouterr()
    json.loads(printed.out)
    assert "a warning from the binding" in printed.err


def test_the_command_loads_without_a_qt_binding() -> None:
    """Import the command and print its help in a process where no Qt binding can be imported."""
    done = subprocess.run(
        [sys.executable, "-c", WITHOUT_QT], capture_output=True, text=True, check=False
    )

    assert done.returncode == 0, done.stderr
    assert "--example" in done.stdout


def test_the_example_without_a_qt_binding_names_the_extras(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Exit with 1 and name the extras to install when the example cannot be imported."""
    monkeypatch.setitem(sys.modules, "redsun.examples", None)

    assert main(["--example"]) == 1
    assert "redsun[pyqt]" in capsys.readouterr().err


@pytest.mark.qt
@pytest.mark.parametrize(
    "error",
    [
        BuildError("a strict session skipped a hook"),
        HookError("a provider does not implement the point"),
        OSError("the log folder cannot be created"),
    ],
    ids=["build", "hook", "folder"],
)
def test_a_session_that_cannot_start_is_reported_without_a_traceback(
    error: Exception,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Exit with 1 and print the reason when the example's session cannot be built."""

    def refuse(session: ExampleApp) -> None:
        raise error

    monkeypatch.setattr(ExampleApp, "run", refuse)

    assert main(["--example"]) == 1
    assert str(error) in capsys.readouterr().err


@pytest.mark.qt
def test_run_starts_the_session_the_files_describe(
    mock_plugin: None,
    qapp: QApplication,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Merge the files in order and start the Qt session they name."""
    layer = tmp_path / "layer.yaml"
    layer.write_text(
        "devices:\n  stage:\n    plugin_name: mock-bundle\n"
        "    plugin_id: mock-stage\n    axis: Y\n"
    )
    started: list[dict[str, object]] = []

    def record(session: QtSession) -> None:
        started.append(session.serialize())
        # as the real `run` ends: with the exit code of the event loop
        raise SystemExit(0)

    monkeypatch.setattr(QtSession, "run", record)

    with pytest.raises(SystemExit) as exited:
        main(["run", str(CONFIGS / "mock_session.yaml"), str(layer)])

    assert exited.value.code == 0
    [config] = started
    assert config["devices"]["stage"]["axis"] == "Y"  # type: ignore[index]


@pytest.mark.parametrize(
    ("content", "reason"),
    [
        (None, "could not start. [Errno 2] No such file or directory"),
        ("session: s\nfrontend: nowhere\n", "frontend 'nowhere'"),
        ("session: s\n", "names no frontend, so it has nothing to show. Name one"),
    ],
    ids=["missing file", "unknown frontend", "no frontend"],
)
def test_run_refuses_a_session_it_cannot_start(
    content: str | None,
    reason: str,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Exit with 1 and say why for a missing file, an unknown frontend and a file naming no frontend."""
    path = tmp_path / "session.yaml"
    if content is not None:
        path.write_text(content)

    assert main(["run", str(path)]) == 1
    assert reason in capsys.readouterr().err


def test_run_takes_a_socket_on_its_standard_input_as_a_pipe(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Accept a socket on standard input for the option, which a launcher built on `libuv` gives."""
    fstat = os.fstat
    socket = os.stat_result((stat.S_IFSOCK | 0o600, 0, 0, 0, 0, 0, 0, 0, 0, 0))
    monkeypatch.setattr(os, "fstat", lambda fd: socket if fd == 0 else fstat(fd))

    assert main(["run", "--stop-on-stdin-close", str(tmp_path / "missing.yaml")]) == 1
    assert "could not start" in capsys.readouterr().err


@pytest.mark.qt
def test_run_reports_a_session_that_fails_to_build(
    mock_plugin: None,
    qapp: QApplication,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Exit with 1 and print the reason when the session raises while it starts."""

    def refuse(session: QtSession) -> None:
        raise BuildError("a strict session skipped a component")

    monkeypatch.setattr(QtSession, "run", refuse)

    assert main(["run", str(CONFIGS / "mock_session.yaml")]) == 1
    assert "a strict session skipped a component" in capsys.readouterr().err


@pytest.mark.qt
def test_run_lets_a_shutdown_error_through_with_its_traceback(
    mock_plugin: None,
    qapp: QApplication,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Leave `ShutdownError` uncaught, so it is not reported as a session that could not start."""

    def fail_at_shutdown(session: QtSession) -> None:
        raise ShutdownError("a release raised") from OSError("gone")

    monkeypatch.setattr(QtSession, "run", fail_at_shutdown)

    with pytest.raises(ShutdownError):
        main(["run", str(CONFIGS / "mock_session.yaml")])

    assert "could not start" not in capsys.readouterr().err


@pytest.mark.qt
def test_run_keeps_an_interrupt_it_did_not_request(
    mock_plugin: None, qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Let a `KeyboardInterrupt` the command did not request leave it, so Python ends the process as interrupted."""

    def interrupt(session: QtSession) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(QtSession, "run", interrupt)

    with pytest.raises(KeyboardInterrupt):
        main(["run", str(CONFIGS / "mock_session.yaml")])


def test_check_prints_the_report_as_json(
    mock_plugin: None, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Print the check's report as JSON, and exit with 1 when a record failed."""
    session = tmp_path / "session.yaml"
    session.write_text(
        "session: s\npresenters:\n  ghost:\n    plugin_name: nope\n    plugin_id: x\n"
    )

    assert main(["check", str(session)]) == 1

    report = CheckReport.model_validate_json(capsys.readouterr().out)
    assert [(c.name, c.status) for c in report.components] == [("ghost", "failed")]


def test_check_exits_with_0_when_only_undecided(
    mock_plugin: None, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Exit with 0 when nothing failed, listing what could not be decided."""
    session = tmp_path / "session.yaml"
    session.write_text(
        "session: s\npresenters:\n  m:\n    plugin_name: mock-bundle\n"
        "    plugin_id: mock-motor\nviews:\n  v:\n    plugin_name: mock-bundle\n"
        "    plugin_id: mock-motor-view\nwiring:\n  m.sig_unknown: v.refresh\n"
    )

    assert main(["check", str(session)]) == 0

    report = CheckReport.model_validate_json(capsys.readouterr().out)
    assert ("wiring", "m.sig_unknown -> v.refresh", "undecided") in [
        (lookup.section, lookup.name, lookup.status) for lookup in report.lookups
    ]


def test_a_report_puts_the_log_level_back(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Restore the `redsun` logger's level after a report, also one whose files can't be read."""
    logger = logging.getLogger("redsun")
    before = logger.level

    main(["check", str(tmp_path / "missing.yaml")])

    assert logger.level == before


@pytest.mark.qt
def test_run_reports_a_type_error_from_the_file_without_a_traceback(
    mock_plugin: None,
    qapp: QApplication,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Exit with 1 and the reason when the file declares a stack half twice."""
    session = tmp_path / "session.yaml"
    session.write_text(
        "session: s\nfrontend: qt\npresenters:\n  motor_view:\n"
        "    plugin_name: mock-bundle\n    plugin_id: mock-late\n"
        "stacks:\n  motor:\n    plugin_name: mock-bundle\n    plugin_id: mock-motor\n"
    )

    assert main(["run", str(session)]) == 1
    assert "already" in capsys.readouterr().err


def test_describe_prints_the_report_as_json_and_exits_0_with_a_failure(
    mock_plugin: None, capsys: pytest.CaptureFixture[str]
) -> None:
    """Print every installed component as JSON, and exit with 0 when one failed."""
    assert main(["describe"]) == 0

    report = json.loads(capsys.readouterr().out)
    mine = {
        c["plugin_id"]: c
        for c in report["components"]
        if c["plugin_name"] == "mock-bundle"
    }
    assert mine["mock-motor"]["status"] == "passed"
    assert mine["described"]["status"] == "failed"
    assert "scale" in mine["described"]["notes"]


def test_describe_gives_no_record_for_a_plugin_without_components(
    a_plugin_with_services_only: None, capsys: pytest.CaptureFixture[str]
) -> None:
    """Give no record for a plugin that lists no component."""
    assert main(["describe"]) == 0

    report = json.loads(capsys.readouterr().out)
    assert "services-only" not in [c["plugin_name"] for c in report["components"]]


def test_describe_s_schema_accepts_the_example_session_file(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Accept the example's session file against the schema `describe` prints."""
    assert main(["describe"]) == 0

    schema = json.loads(capsys.readouterr().out)["schema"]
    Draft202012Validator(schema).validate(
        {**ExampleApp.config, **example_config("qlementine")}
    )


@pytest.mark.parametrize("command", ["describe", "check"])
def test_a_report_leaves_out_what_a_plugin_prints_on_import(
    command: str, mock_plugin: None, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Send what a plugin prints while its classes are read to standard error, so standard output stays the report."""
    session = tmp_path / "session.yaml"
    session.write_text(
        "session: s\n"
        "devices:\n"
        "  stage: {plugin_name: mock-bundle, plugin_id: mock-stage}\n"
    )
    arguments = [str(session)] if command == "check" else []
    real = parameters_of

    def noisy(*args: Any, **kwargs: Any) -> Any:
        print("a warning from the plugin")
        return real(*args, **kwargs)

    with mock.patch(f"redsun._{command}.parameters_of", side_effect=noisy):
        assert main([command, *arguments]) == 0

    printed = capsys.readouterr()
    json.loads(printed.out)
    assert "a warning from the plugin" in printed.err


@pytest.mark.parametrize(
    "arguments",
    [
        ["check"],
        ["check", "s.yaml", "--json"],
        ["run", "s.yaml", "--mock"],
        ["describe", "p"],
    ],
    ids=["no file", "json", "mock", "plugin"],
)
def test_an_argument_the_command_does_not_take_exits_2(
    arguments: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    """Exit with 2, the usage on stderr and nothing on stdout, for a missing file or an option the command dropped."""
    with pytest.raises(SystemExit) as exited:
        main(arguments)

    assert exited.value.code == 2
    printed = capsys.readouterr()
    assert printed.out == ""
    assert "usage: redsun" in printed.err


def test_a_report_is_written_as_utf_8_whatever_the_console_encoding(
    tmp_path: Path,
) -> None:
    """Write the report as UTF-8 even when standard output is set to ASCII."""
    missing = tmp_path / "séance.yaml"

    done = subprocess.run(
        [sys.executable, "-m", "redsun", "check", str(missing)],
        capture_output=True,
        check=False,
        env={**os.environ, "PYTHONIOENCODING": "ascii"},
    )

    assert done.returncode == 1, done.stderr
    assert "séance" in str(json.loads(done.stdout.decode("utf-8")))


@pytest.mark.parametrize(
    "arguments",
    [["plugins"], ["describe"], ["check", "session.yaml"]],
    ids=["plugins", "describe", "check"],
)
def test_a_report_is_all_its_command_prints_beside_a_plugin_that_fails_to_load(
    arguments: list[str], tmp_path: Path
) -> None:
    """Print the report alone on standard output, though an invalid manifest is logged beside it."""
    (tmp_path / "redsun.yaml").write_text("widgets: {}\n")
    (tmp_path / "session.yaml").write_text("session: s\n")
    paths = [str(LAUNCHABLE), *filter(None, [os.environ.get("PYTHONPATH")])]

    done = subprocess.run(
        [
            sys.executable,
            "-c",
            kept_under(tmp_path) + BESIDE_A_BAD_PLUGIN,
            str(tmp_path),
            str(MOCK_BUNDLE),
            *arguments,
        ],
        capture_output=True,
        text=True,
        check=False,
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": os.pathsep.join(paths)},
    )

    json.loads(done.stdout)


@pytest.mark.qt
def test_the_example_refuses_a_command_after_it(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Exit with 2 instead of opening the example when a command follows `--example STYLE`."""

    def record(session: ExampleApp) -> None:
        raise SystemExit(0)

    monkeypatch.setattr(ExampleApp, "run", record)

    with pytest.raises(SystemExit) as exited:
        main(["--example", "napari", "plugins"])

    assert exited.value.code == 2
    assert "--example" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("command", "said"),
    [
        ("plugins", "what each one offers"),
        ("describe", "presenter and view takes"),
        ("check", "without building it"),
        ("run", "with the frontend they name"),
    ],
)
def test_each_command_says_what_it_does_in_its_own_help(
    command: str, said: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """Describe the command in its own help, beside its arguments."""
    with pytest.raises(SystemExit) as exited:
        main([command, "--help"])

    assert exited.value.code == 0
    assert said in " ".join(capsys.readouterr().out.split())
