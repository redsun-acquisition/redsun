"""Tests for the JSON schemas committed under `schemas/`."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts.export_schemas import schema_files

SCHEMAS = Path(__file__).parent.parent / "schemas"


@pytest.mark.parametrize("path", sorted(schema_files()), ids=Path.as_posix)
def test_the_committed_schema_is_the_one_the_models_produce(path: Path) -> None:
    """Match each committed schema with the one its model produces."""
    committed = json.loads((SCHEMAS / path).read_text(encoding="utf-8"))
    assert committed == schema_files()[path], (
        f"{path} is stale; regenerate it with `uv run python scripts/export_schemas.py`,"
        " after moving REPORT_RELEASE to the coming release if a report changed"
        " and REPORT_RELEASE has shipped"
    )
