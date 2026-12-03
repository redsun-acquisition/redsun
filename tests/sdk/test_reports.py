"""Tests for the reports the `redsun` command prints."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from redsun._reports import CheckReport, Component, Refusal, report_schemas

SCHEMAS = Path(__file__).parent.parent.parent / "schemas"


@pytest.mark.parametrize("name", sorted(report_schemas()))
def test_the_committed_schema_is_the_one_the_models_produce(name: str) -> None:
    """Fail when a report's model changed and its committed schema did not."""
    committed = json.loads((SCHEMAS / f"{name}.schema.json").read_text("utf-8"))

    assert committed == report_schemas()[name], (
        "regenerate it with `uv run python scripts/export_schemas.py`"
    )


@pytest.mark.parametrize("name", sorted(report_schemas()))
def test_every_key_of_a_report_is_required_in_its_schema(name: str) -> None:
    """Require every top-level key of a report, so a generated reader makes none optional."""
    schema = report_schemas()[name]

    assert set(schema["required"]) == set(schema["properties"])
    assert all("default" not in key for key in schema["properties"].values())


def test_a_check_report_prints_a_component_s_class_under_the_key_class() -> None:
    """Print a component's class path under `class`, as the session file writes it."""
    report = CheckReport(
        components=[
            Component.model_validate(
                {
                    "name": "stage",
                    "group": "devices",
                    "plugin_name": "mylab",
                    "plugin_id": "motor",
                    "class": "mylab.devices:MyMotor",
                    "status": "passed",
                }
            )
        ],
        skipped=[],
    )

    assert '"class": "mylab.devices:MyMotor"' in report.to_json()


def test_a_kind_added_later_still_matches_the_schema() -> None:
    """Accept a refusal of a kind this release does not write, as a reader of an older schema must."""
    report = CheckReport(
        refusals=[Refusal(kind="later-kind", where="x", message="m")], skipped=[]
    )

    Draft202012Validator(report_schemas()["check-report"]).validate(
        json.loads(report.to_json())
    )
