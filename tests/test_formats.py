"""Tests that the files of every released format still load."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from redsun._config import validate_session
from redsun._manifest import PluginManifest

FORMATS = Path(__file__).parent / "formats"
"""One folder per kind of file, then one per released format version."""


def relative(path: Path) -> str:
    """Return *path* as written under `FORMATS`, to name a test case."""
    return path.relative_to(FORMATS).as_posix()


@pytest.mark.parametrize(
    "path", sorted(FORMATS.glob("session-file/*/*.yaml")), ids=relative
)
def test_a_released_session_file_still_loads(path: Path) -> None:
    """Load every session file of every released format, at the version its folder names."""
    loaded = validate_session([path], yaml.safe_load(path.read_text(encoding="utf-8")))
    assert loaded.schema_version == int(path.parent.name)


@pytest.mark.parametrize(
    "path", sorted(FORMATS.glob("plugin-manifest/*/*.yaml")), ids=relative
)
def test_a_released_manifest_still_loads(path: Path) -> None:
    """Load every plugin manifest of every released format, at the version its folder names."""
    loaded = PluginManifest.model_validate(
        yaml.safe_load(path.read_text(encoding="utf-8"))
    )
    assert loaded.schema_version == int(path.parent.name)
