"""What the `redsun` command reports, as models that print as JSON."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Final, Literal, get_args

from pydantic import BaseModel, ConfigDict, Field

from redsun import __version__

from ._config import frontends
from ._manifest import survey

if TYPE_CHECKING:
    from ._manifest import Found, PluginManifest

DIALECT: Final = "https://json-schema.org/draft/2020-12/schema"
"""The JSON Schema dialect the schemas of the reports are written in."""

Group = Literal[
    "devices", "presenters", "views", "stacks", "providers", "services", "hooks"
]
"""A group of a plugin manifest."""

GROUPS: Final[tuple[Group, ...]] = get_args(Group)
"""The groups, in the order a report lists them."""

Status = Literal["passed", "failed", "undecided"]
"""The outcome of a check: certain to work, certain to fail, or not knowable without a build."""

DescribedGroup = Literal["devices", "presenters", "views"]
"""The groups of a manifest whose components `redsun describe` describes."""


class Refusal(BaseModel, frozen=True, use_attribute_docstrings=True):
    """Something a command refused: a manifest, a value or a session."""

    kind: str = Field(examples=["manifest", "value", "session"])
    """What was refused; a reader treats a kind it does not know as any other refusal.

    `manifest` is a plugin manifest that was skipped, or a suggestion in one
    of a service it does not list; `value` a value of a session file that is
    refused, or that breaks the type or the limits its class declares; and
    `session` a session that cannot be made or read at all, or an entry
    missing a key without which the build stops.
    """

    where: str
    """What it was found in: for a manifest, the name of the plugin, followed by the key path of a suggestion; for a value, its key path; for a session, the files, or the path of the entry that stops the build."""

    message: str
    """What is wrong, written for a person to read."""

    code: str | None = Field(
        default=None,
        examples=[
            "frontend-unusable",
            "schema-version-unsupported",
            "keyword-missing",
        ],
    )
    """The cause, for a program that acts on it; absent when the refusal names none.

    A reader treats a code it does not know as none.
    """


class Entry(BaseModel, frozen=True, use_attribute_docstrings=True):
    """One entry of a plugin manifest."""

    group: Group
    """The group of the manifest the entry is listed under."""

    plugin_id: str
    """The id a session file gives as `plugin_id`."""

    class_path: str | None = Field(default=None, alias="class")
    """The class the entry names, as `module:ClassName`; absent for a service."""

    module: str | None = None
    """The module a service is run from; absent for every other group."""


class Plugin(BaseModel, frozen=True, use_attribute_docstrings=True):
    """An installed plugin whose manifest loaded."""

    plugin_name: str
    """The name a session file gives as `plugin_name`."""

    distribution: str | None = None
    """The distribution that installs the plugin; absent when it is unknown."""

    version: str | None = None
    """The version of that distribution."""

    entries: list[Entry]
    """What the manifest lists, by group and then by id."""


class Report(BaseModel, frozen=True, use_attribute_docstrings=True):
    """What every report of the `redsun` command starts with."""

    model_config = ConfigDict(json_schema_serialization_defaults_required=True)

    redsun_version: str = Field(default_factory=lambda: __version__)
    """The version of `redsun` that wrote the report."""

    refusals: list[Refusal] = Field(default_factory=list)
    """What the command refused, empty when nothing is."""

    def to_json(self) -> str:
        """Return the report as the JSON the command prints."""
        return self.model_dump_json(by_alias=True, exclude_none=True, indent=2)


class Component(BaseModel, frozen=True, use_attribute_docstrings=True):
    """One declared component, service or hook provider, and what a check found."""

    name: str
    """The name the session declares it under."""

    group: Group
    """The section of the session file it belongs to."""

    plugin_name: str | None = None
    """The plugin its entry names; absent for a class the session declares in code."""

    plugin_id: str | None = None
    """The id of its entry in that plugin's manifest."""

    class_path: str | None = Field(default=None, alias="class")
    """Its class, as `module:ClassName`; absent when it could not be found."""

    status: Status
    """Whether it would be built."""

    reason: str | None = None
    """Why it failed, or why the check could not decide."""

    code: str | None = Field(
        default=None,
        examples=["plugin-not-found", "keyword-missing", "key-not-taken"],
    )
    """The cause of a failure, for a program that acts on it; absent when the record names none.

    A reader treats a code it does not know as none.
    """


class Lookup(BaseModel, frozen=True, use_attribute_docstrings=True):
    """One name the session file looks up, and what a check found."""

    section: Literal["layout", "wiring", "pairs", "stacks"]
    """The section of the session file the name is in."""

    name: str
    """The name as the section writes it, such as `ctrl.sig_moved -> panel.show`."""

    status: Status
    """Whether the name would be found."""

    reason: str | None = None
    """Why it failed, or why the check could not decide."""


class CheckReport(Report, frozen=True):
    """Whether a session file would build, found without building it."""

    components: list[Component] = Field(default_factory=list)
    """Each declared component, service and hook provider."""

    lookups: list[Lookup] = Field(default_factory=list)
    """Each name in `layout`, `wiring`, `pairs` and the stacks."""


class RegisteredFrontend(BaseModel, frozen=True, use_attribute_docstrings=True):
    """A frontend registered under `redsun.frontends`, and whether it imports."""

    name: str
    """The name a session file gives as `frontend`."""

    status: Literal["passed", "failed"]
    """Whether its session class imports."""

    reason: str | None = None
    """Why it failed."""


class PluginsReport(Report, frozen=True):
    """The installed plugins and what each one offers."""

    plugins: list[Plugin] = Field(default_factory=list)
    """The plugins whose manifest loaded, in the order they were found."""

    frontends: list[RegisteredFrontend] = Field(default_factory=list)
    """The registered frontends, by name."""


class Described(BaseModel, frozen=True, use_attribute_docstrings=True):
    """One device, presenter or view of a manifest, and the keys its entry takes."""

    plugin_name: str
    """The plugin listing it, as a session file names it."""

    group: DescribedGroup
    """The group of the manifest it is listed under."""

    plugin_id: str
    """The id a session file gives as `plugin_id`."""

    class_path: str = Field(alias="class")
    """The class the manifest names, as `module:ClassName`."""

    status: Literal["passed", "failed"]
    """Whether the session can build it, as far as its constructor tells."""

    definition: str | None = None
    """The key, under the report's `$defs`, of the schema of the keys its class takes.

    Absent when its class cannot be imported or its signature read.
    """

    suggested_services: dict[str, str] | None = None
    """For a device, the services its plugin ships for it, empty when it suggests none.

    Each is given by the constructor keyword whose value its prefix fills, and
    is the id of a service under the same plugin's `services`, not a session
    key. A suggestion of a service the plugin does not list is left out and
    is one of the report's `refusals`. Absent on a presenter and a view.
    """

    notes: dict[str, str] | None = None
    """What could not be described of each parameter, by its name; absent when every parameter is."""

    reason: str | None = None
    """Why it failed."""


class DescribeReport(Report, frozen=True):
    """The keys each installed device, presenter and view takes."""

    components: list[Described] = Field(default_factory=list)
    """The devices, presenters and views, plugin by plugin, in the order of the manifest's groups."""

    json_schema: dict[str, Any] = Field(alias="schema")
    """The JSON Schema of a session file of this environment.

    An entry whose plugin keys name a described class is held to that class's
    definition under `$defs`; any other entry is held only to the keys every
    entry of its section takes.
    """


def manifest_refusal(found: Found) -> Refusal:
    """Return the refusal of a manifest `survey` skipped."""
    return Refusal(
        kind="manifest", where=found.name, message=found.problem, code=found.code
    )


def suggestion_refusals(plugin_name: str, manifest: PluginManifest) -> list[Refusal]:
    """Return the refusal of each service a device of *manifest* suggests and the manifest does not list."""
    return [
        Refusal(
            kind="manifest",
            where=f"{plugin_name}.devices.{device_id}.suggested_services.{keyword}",
            message=f"device {device_id!r} suggests service {service_id!r}, "
            "which services does not list",
        )
        for device_id, device in manifest.devices.items()
        for keyword, service_id in (device.suggested_services or {}).items()
        if service_id not in manifest.services
    ]


def plugins_report() -> PluginsReport:
    """Return the installed plugins and the registered frontends, with a refusal for each manifest that was skipped and each suggestion of an unlisted service."""
    plugins: list[Plugin] = []
    refusals: list[Refusal] = []
    for found in survey():
        if found.manifest is None:
            refusals.append(manifest_refusal(found))
            continue
        refusals.extend(suggestion_refusals(found.name, found.manifest))
        entries: list[Entry] = []
        for group in GROUPS:
            for plugin_id, listed in sorted(getattr(found.manifest, group).items()):
                if group == "services":
                    entry = Entry(
                        group=group, plugin_id=plugin_id, module=listed.module
                    )
                else:
                    entry = Entry.model_validate(
                        {
                            "group": group,
                            "plugin_id": plugin_id,
                            "class": listed.class_path,
                        }
                    )
                entries.append(entry)
        plugins.append(
            Plugin(
                plugin_name=found.name,
                distribution=found.distribution,
                version=found.version,
                entries=entries,
            )
        )
    registered: list[RegisteredFrontend] = []
    for name, entry_point in sorted(frontends().items()):
        try:
            entry_point.load()
        # a QT_API qtpy does not know raises ValueError, a renamed class AttributeError
        except (ImportError, AttributeError, RuntimeError, ValueError) as error:
            registered.append(
                RegisteredFrontend(
                    name=name, status="failed", reason=f"cannot be imported: {error}"
                )
            )
        else:
            registered.append(RegisteredFrontend(name=name, status="passed"))
    return PluginsReport(refusals=refusals, plugins=plugins, frontends=registered)


def report_schemas() -> dict[str, dict[str, Any]]:
    """Return the JSON Schema of each report, by the name of its file."""
    reports: dict[str, type[Report]] = {
        "check-report": CheckReport,
        "plugins-report": PluginsReport,
        "describe-report": DescribeReport,
    }
    return {
        name: {
            "$schema": DIALECT,
            **report.model_json_schema(by_alias=True, mode="serialization"),
        }
        for name, report in reports.items()
    }
