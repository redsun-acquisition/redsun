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
