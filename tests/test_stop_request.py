"""Stopping a session on request, from another thread or from the process that started it."""

from __future__ import annotations

import subprocess
import sys
from typing import TYPE_CHECKING

import pytest

from tests.sdk.helpers import kept_under

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = pytest.mark.qt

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

LIBRARY = """
import sys
import threading

from qtpy.QtCore import QTimer

from redsun import AsHook, AsPresenter
from redsun.qt import QtSession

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


class Plain(QtSession):
    config = {"session": "stopped"}

    tunable: AsPresenter[Tunable]

    def show(self) -> None:
        super().show()
        QTimer.singleShot(0, self.after_start)

    def after_start(self) -> None:
        self.tunable.step = 9.0
        if CASE == "prompt":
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


{"plain": Plain, "prompt": Plain, "hook": Hooked, "release": Failing}[CASE]().run()
"""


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


@pytest.mark.parametrize("case", ["plain", "prompt", "hook"])
def test_a_requested_stop_closes_the_window_without_asking(
    case: str, tmp_path: Path
) -> None:
    """Close a running session on request, past its unsaved changes, an open prompt and a refusing close hook."""
    done = run_script(LIBRARY, tmp_path, case)

    assert done.returncode == 0, done.stdout + done.stderr
    assert "asked" not in done.stdout
    assert "Traceback" not in done.stderr


def test_a_release_that_raises_ends_the_run_with_shutdown_error(
    tmp_path: Path,
) -> None:
    """Raise `ShutdownError` from the release's error once the loop ends, so the process exits 1."""
    done = run_script(LIBRARY, tmp_path, "release")

    assert done.returncode == 1
    assert "ShutdownError" in done.stderr
    assert "the presenter could not let go" in done.stderr
