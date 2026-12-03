"""Stopping a session on request, from another thread or from the process that started it."""

from __future__ import annotations

import subprocess
import sys
import threading
import time
from typing import TYPE_CHECKING

import pytest

from tests.sdk.helpers import kept_under

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

pytestmark = pytest.mark.qt

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

windows_only = pytest.mark.skipif(
    sys.platform != "win32", reason="a console window exists on Windows only"
)

CLI = """
import os
import sys
from importlib.metadata import EntryPoint
from pathlib import Path
from unittest import mock

from qtpy.QtCore import QTimer

from redsun._cli import main
from redsun.qt import QtSession

shown = QtSession.show


def show(self: QtSession) -> None:
    shown(self)
    QTimer.singleShot(0, lambda: print("event loop running", flush=True))


QtSession.show = show
if sys.argv[3:] == ["read-error"]:
    read = os.read

    def failing_read(fd: int, size: int) -> bytes:
        if fd == 0:
            raise ConnectionResetError("the launcher is gone")
        return read(fd, size)

    os.read = failing_read
entry = mock.Mock(spec=EntryPoint)
entry.name = "stand-ins"
entry.value = "redsun.yaml"
entry.dist = None
with (
    mock.patch("redsun._manifest.entry_points", return_value=[entry]),
    mock.patch("redsun._manifest.files", side_effect=lambda _: Path(sys.argv[1])),
):
    sys.exit(main(["run", "--stop-on-stdin-close", sys.argv[2]]))
"""

REFUSED = """
import sys

from redsun._cli import main

sys.exit(main(["run", "--stop-on-stdin-close", "missing.yaml"]))
"""

SERVICE_START = """
import sys
import threading
import time
from pathlib import Path
from typing import Annotated

from redsun import AsService, Launch, Session

STARTED = Path(sys.argv[1]) / "started"
GO = Path(sys.argv[1]) / "go"


class Starting(Session):
    stand_in: Annotated[
        AsService,
        Launch(
            "mock_pkg.service.stand_in",
            ready="stand-in ready",
            args={"touch": str(STARTED), "ready-when": str(GO)},
        ),
    ]


def stop_once_started(session: Session) -> None:
    while not STARTED.exists():
        time.sleep(0.05)
    session.request_stop()
    session.request_stop()
    GO.touch()


session = Starting()
threading.Thread(target=stop_once_started, args=(session,), daemon=True).start()
try:
    session.build()
except KeyboardInterrupt:
    print("interrupted", flush=True)
"""

LATE = """
from redsun import Session


class Late(Session):
    config = {"session": "late"}


session = Late()
session.build()
session.shutdown()
session.request_stop()
print("no interrupt", flush=True)
"""

LIBRARY = """
import os
import sys
import threading

from qtpy.QtCore import QEvent, QEventLoop, QObject, QPoint, Qt, QTimer
from qtpy.QtGui import QCloseEvent
from qtpy.QtWidgets import QDialog, QMenu, QWidget

from redsun import AsHook, AsPresenter, AsView
from redsun.qt import Central, QtSession

CASE = sys.argv[1]


class Tunable:
    def __init__(self, name: str, *, step: float = 1.0) -> None:
        self.name = name
        self.step = step

    def serialize(self) -> dict[str, float]:
        return {"step": self.step}


class Refuses:
    def confirm_close(self) -> bool:
        print("asked", flush=True)
        return False


class Fails:
    def __init__(self, name: str) -> None:
        self.name = name

    def shutdown(self) -> None:
        raise OSError("the presenter could not let go")


class Refusing(QDialog):
    def closeEvent(self, event: QCloseEvent | None) -> None:
        if event is not None:
            event.ignore()


class Stubborn(QWidget):
    def closeEvent(self, event: QCloseEvent | None) -> None:
        if event is not None:
            event.ignore()


class StopOnShow(QObject):
    def __init__(self, session: QtSession) -> None:
        super().__init__()
        self.session = session
        self.fired = False

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        # the interrupt surfaces in this callback, which the binding swallows
        if event is not None and event.type() == QEvent.Type.Show and not self.fired:
            self.fired = True
            stop = threading.Thread(target=self.session.request_stop)
            stop.start()
            stop.join()
        return False


class Swallows(QWidget):
    placement = Central()
    fired = False

    def __init__(self, name: str, parent: QWidget) -> None:
        super().__init__(parent)
        self.name = name
        QWidget(self)

    def event(self, event: QEvent) -> bool:
        # the interrupt surfaces in this callback, which the binding swallows
        if not self.fired:
            self.fired = True
            stop = threading.Thread(target=SESSION.request_stop)
            stop.start()
            stop.join()
        return super().event(event)


class Plain(QtSession):
    config = {"session": "stopped"}

    tunable: AsPresenter[Tunable]

    def show(self) -> None:
        if CASE == "showing":
            self.stop_on_show = StopOnShow(self)
            self.main_window.installEventFilter(self.stop_on_show)
        super().show()
        QTimer.singleShot(0, self.after_start)

    def after_start(self) -> None:
        self.tunable.step = 9.0
        if CASE in ("showing", "building"):
            QTimer.singleShot(10_000, lambda: os._exit(3))
        elif CASE == "menu":
            menu = QMenu(self.main_window)
            menu.addAction("item")
            threading.Timer(0.5, self.request_stop).start()
            menu.exec(QPoint(0, 0))
            if not self.is_built:
                print("shut down under a nested loop", flush=True)
        elif CASE == "refusing":
            QTimer.singleShot(10_000, lambda: os._exit(3))
            threading.Timer(0.5, self.request_stop).start()
            Refusing(self.main_window).exec()
        elif CASE == "stubborn":
            QTimer.singleShot(3_000, lambda: os._exit(3))
            threading.Timer(0.5, self.request_stop).start()
            self.stubborn = Stubborn()
            self.stubborn.setWindowModality(Qt.WindowModality.ApplicationModal)
            self.stubborn.show()
            QEventLoop().exec()
        elif CASE == "prompt":
            threading.Timer(0.5, self.request_stop).start()
            self.main_window.close()
        else:
            threading.Thread(target=self.request_twice, daemon=True).start()

    def request_twice(self) -> None:
        self.request_stop()
        self.request_stop()


class Hooked(Plain):
    confirm_close: AsHook[Refuses]


class Failing(Plain):
    fails: AsPresenter[Fails]


class Building(Plain):
    swallows: AsView[Swallows]


SESSION = {
    "plain": Plain,
    "prompt": Plain,
    "showing": Plain,
    "menu": Plain,
    "refusing": Plain,
    "stubborn": Plain,
    "building": Building,
    "hook": Hooked,
    "release": Failing,
}[CASE]()
SESSION.run()
"""


@pytest.fixture
def session_file(tmp_path: Path) -> Path:
    """Write a plugin listing the stand-in service, and a Qt session file launching it."""
    plugin = tmp_path / "plugin"
    plugin.mkdir()
    (plugin / "redsun.yaml").write_text(
        "services:\n"
        "  stand-in:\n"
        "    module: mock_pkg.service.stand_in\n"
        "    ready: stand-in ready\n"
    )
    path = tmp_path / "session.yaml"
    path.write_text(
        "session: stopped\n"
        "frontend: qt\n"
        "services:\n"
        "  ioc:\n"
        "    plugin_name: stand-ins\n"
        "    plugin_id: stand-in\n"
        "    args:\n"
        f"      touch: {(tmp_path / 'started').as_posix()}\n"
        f"      ready-when: {(tmp_path / 'go').as_posix()}\n"
    )
    return path


def start_cli(
    session_file: Path, tmp_path: Path, *extra: str, creationflags: int = 0
) -> tuple[subprocess.Popen[str], list[str], threading.Thread]:
    """Start `redsun run --stop-on-stdin-close` on *session_file*, collecting its output lines."""
    child = subprocess.Popen(
        [
            sys.executable,
            "-c",
            kept_under(tmp_path) + CLI,
            str(tmp_path / "plugin"),
            str(session_file),
            *extra,
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        creationflags=creationflags,
    )
    lines: list[str] = []
    assert child.stdout is not None
    reader = threading.Thread(target=lines.extend, args=(child.stdout,), daemon=True)
    reader.start()
    return child, lines, reader


def wait_for(
    child: subprocess.Popen[str],
    lines: list[str],
    condition: Callable[[], bool],
    what: str,
    timeout: float = 60.0,
) -> None:
    """Return once *condition* holds, failing the test if *child* exits first or after *timeout* seconds."""
    deadline = time.monotonic() + timeout
    while not condition():
        if child.poll() is not None or time.monotonic() > deadline:
            pytest.fail(f"no {what}; the child printed:\n" + "".join(lines))
        time.sleep(0.05)


def run_script(
    script: str, tmp_path: Path, *args: str
) -> subprocess.CompletedProcess[str]:
    """Run *script* in a child process whose session keeps its files under *tmp_path*."""
    return subprocess.run(
        [sys.executable, "-c", kept_under(tmp_path) + script, *args],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def test_a_stop_during_the_service_start_stops_the_service(
    launchable: None, tmp_path: Path
) -> None:
    """Stop a service whose start an interrupt cut short, and leave the build with the interrupt."""
    done = run_script(SERVICE_START, tmp_path, str(tmp_path))

    assert done.returncode == 0, done.stdout + done.stderr
    assert "interrupted" in done.stdout
    assert "Service 'stand_in' stopped with exit code 0" in done.stdout


def test_a_stop_requested_after_the_session_shut_down_does_nothing(
    tmp_path: Path,
) -> None:
    """Raise no interrupt for a stop requested once the session shut down."""
    done = run_script(LATE, tmp_path)

    assert done.returncode == 0, done.stdout + done.stderr
    assert "no interrupt" in done.stdout


@pytest.mark.parametrize(
    "case", ["plain", "prompt", "menu", "refusing", "showing", "hook"]
)
def test_a_requested_stop_closes_the_window_without_asking(
    case: str, tmp_path: Path
) -> None:
    """Close a running session on request, past its unsaved changes, an open prompt, menu or refusing dialog and a refusing close hook, and on a request made while the window shows."""
    done = run_script(LIBRARY, tmp_path, case)

    assert done.returncode == 0, done.stdout + done.stderr
    assert "asked" not in done.stdout
    assert "shut down under a nested loop" not in done.stdout
    assert "Traceback" not in done.stderr


def test_a_stop_swallowed_while_the_views_build_still_shuts_the_session_down(
    tmp_path: Path,
) -> None:
    """Shut the session down once its loop runs, when the interrupt of a stop requested while a view builds lands in a Qt callback."""
    done = run_script(LIBRARY, tmp_path, "building")

    assert "Session shut down" in done.stdout, done.stdout + done.stderr


def test_a_window_refusing_to_close_holds_the_stop_and_is_named_once(
    tmp_path: Path,
) -> None:
    """Log once which window holds a requested stop when it refuses to close inside its own loop."""
    done = run_script(LIBRARY, tmp_path, "stubborn")

    assert done.stdout.count("refuses to close") == 1, done.stdout + done.stderr


def test_a_release_that_raises_ends_the_run_with_shutdown_error(
    tmp_path: Path,
) -> None:
    """Raise `ShutdownError` from the release's error once the loop ends, so the process exits 1."""
    done = run_script(LIBRARY, tmp_path, "release")

    assert done.returncode == 1
    assert "ShutdownError" in done.stderr
    assert "the presenter could not let go" in done.stderr
    logs = "".join(path.read_text(encoding="utf-8") for path in tmp_path.rglob("*.log"))
    assert "the presenter could not let go" in logs


@pytest.mark.parametrize(
    "flags", [0, pytest.param(NO_WINDOW, marks=windows_only, id="no-window")]
)
def test_a_closed_stdin_stops_the_running_session(
    flags: int, launchable: None, session_file: Path, tmp_path: Path
) -> None:
    """Stop the running session once its stdin closes, not at the first line written to it, and stop its service."""
    (tmp_path / "go").touch()
    child, lines, reader = start_cli(session_file, tmp_path, creationflags=flags)
    wait_for(child, lines, lambda: "event loop running\n" in lines, "event loop")
    assert child.stdin is not None
    child.stdin.write("ignored\n")
    child.stdin.flush()
    time.sleep(1)
    assert child.poll() is None, "".join(lines)

    child.stdin.close()
    child.wait(timeout=60)
    reader.join(timeout=10)

    assert child.returncode == 0, "".join(lines)
    assert any("Service 'ioc' stopped with exit code 0" in line for line in lines)


def test_a_closed_stdin_stops_a_served_web_session(
    launchable: None, session_file: Path, tmp_path: Path
) -> None:
    """Stop a web session `run` serves once its stdin closes, exit 0 and stop its service."""
    web = tmp_path / "web.yaml"
    web.write_text(
        session_file.read_text().replace(
            "frontend: qt\n", "frontend: fastapi\nremote:\n  port: 0\n"
        )
    )
    (tmp_path / "go").touch()
    child, lines, reader = start_cli(web, tmp_path)
    wait_for(
        child,
        lines,
        lambda: any("Serving the API on" in line for line in lines),
        "server",
    )
    assert child.stdin is not None

    child.stdin.close()
    child.wait(timeout=60)
    reader.join(timeout=10)

    assert child.returncode == 0, "".join(lines)
    assert any("Service 'ioc' stopped with exit code 0" in line for line in lines)


def test_a_read_error_on_stdin_stops_the_session_as_its_end_does(
    launchable: None, session_file: Path, tmp_path: Path
) -> None:
    """Stop the session with exit 0 when reading standard input fails, as a reset socket does once the launcher is gone."""
    (tmp_path / "go").touch()
    child, lines, reader = start_cli(session_file, tmp_path, "read-error")
    try:
        child.wait(timeout=60)
    finally:
        child.kill()
    reader.join(timeout=10)

    assert child.returncode == 0, "".join(lines)


def test_a_closed_stdin_stops_a_session_still_starting(
    launchable: None, session_file: Path, tmp_path: Path
) -> None:
    """Stop a session whose service is still starting, exit 0 and stop the service."""
    child, lines, reader = start_cli(session_file, tmp_path)
    wait_for(child, lines, (tmp_path / "started").exists, "service process")
    assert child.stdin is not None

    child.stdin.close()
    (tmp_path / "go").touch()
    child.wait(timeout=60)
    reader.join(timeout=10)

    assert child.returncode == 0, "".join(lines)
    assert any("Service 'ioc' stopped with exit code 0" in line for line in lines)


def test_the_option_refuses_a_stdin_that_is_not_a_pipe(tmp_path: Path) -> None:
    """Exit with 1 and name the option when stdin is the null device."""
    done = subprocess.run(
        [sys.executable, "-c", kept_under(tmp_path) + REFUSED],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )

    assert done.returncode == 1
    assert "--stop-on-stdin-close" in done.stderr
