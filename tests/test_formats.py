"""Tests that the files of every released format still load."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from jsonschema import Draft202012Validator

from redsun._config import load, validate_session
from redsun._manifest import PluginManifest

FORMATS = Path(__file__).parent / "formats"
"""One folder per kind of file, then one per released format version."""
SCHEMAS = Path(__file__).parent.parent / "schemas"


def relative(path: Path) -> str:
    """Return *path* as written under `FORMATS`, to name a test case."""
    return path.relative_to(FORMATS).as_posix()


def check_against_its_schema(path: Path) -> None:
    """Validate the file at *path* against the committed schema of its format version."""
    kind, version = path.relative_to(FORMATS).parts[:2]
    schema = json.loads(
        (SCHEMAS / kind / f"v{version}.schema.json").read_text(encoding="utf-8")
    )
    Draft202012Validator(schema).validate(
        yaml.safe_load(path.read_text(encoding="utf-8"))
    )


@pytest.mark.parametrize(
    "path", sorted(FORMATS.glob("session-file/*/*.yaml")), ids=relative
)
def test_a_released_session_file_still_loads(path: Path) -> None:
    """Load every session file of every released format, at the version its folder names, and match it with that version's schema."""
    loaded = validate_session([path], load(path))
    assert loaded.schema_version == int(path.parent.name)
    check_against_its_schema(path)


@pytest.mark.parametrize(
    "path", sorted(FORMATS.glob("plugin-manifest/*/*.yaml")), ids=relative
)
def test_a_released_manifest_still_loads(path: Path) -> None:
    """Load every plugin manifest of every released format, at the version its folder names, and match it with that version's schema."""
    loaded = PluginManifest.model_validate(
        yaml.safe_load(path.read_text(encoding="utf-8"))
    )
    assert loaded.schema_version == int(path.parent.name)
    check_against_its_schema(path)
