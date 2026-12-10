"""Write the JSON schemas of a session file, a plugin manifest and the command reports.

Each lands in `schemas/`, which is committed: a program reading a file or a
report takes its types from there, and a test fails when a schema no longer
matches its model. A file format's schema sits at
`schemas/<kind>/v<version>.schema.json`, and the reports' at
`schemas/reports/<release>/`. A copy of each also lands in
`docs/reference/schemas/`, which the docs build publishes, so an editor can
check a file against it while the file is written.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Final

from redsun._config import SCHEMA_VERSIONS, session_file_schema
from redsun._manifest import MANIFEST_VERSIONS, PluginManifest
from redsun._reports import report_schemas

ROOT = Path(__file__).parent.parent
COMMITTED = ROOT / "schemas"
PUBLISHED = ROOT / "docs" / "reference" / "schemas"
REPORT_RELEASE: Final = "0.19.0"
"""The release whose report shapes `schemas/reports/` is changing."""


def schema_files() -> dict[Path, dict[str, Any]]:
    """Return each committed schema by its path below `schemas/`."""
    files = {
        Path("session-file", f"v{SCHEMA_VERSIONS[-1]}.schema.json"): (
            session_file_schema()
        ),
        Path("plugin-manifest", f"v{MANIFEST_VERSIONS[-1]}.schema.json"): (
            PluginManifest.model_json_schema()
        ),
    }
    for name, schema in report_schemas().items():
        files[Path("reports", REPORT_RELEASE, f"{name}.schema.json")] = schema
    return files


def write(path: Path, schema: dict[str, Any]) -> None:
    """Write *schema* to *path* as indented JSON."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(schema, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {path}")


def main() -> None:
    """Write each schema under `schemas/`, and a copy with no version in its path."""
    for path, schema in schema_files().items():
        write(COMMITTED / path, schema)
        if path.parts[0] == "reports":
            write(PUBLISHED / path.name, schema)
        else:
            write(PUBLISHED / f"{path.parts[0]}.schema.json", schema)


if __name__ == "__main__":
    main()
