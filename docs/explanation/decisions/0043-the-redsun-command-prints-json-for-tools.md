# 43. Make the `redsun` command print JSON for tools

Date: 2026-12-03

## Status

Accepted

## Context

The commands `plugins`, `describe`, `check` and `run` have one reader: a
separate application that manages several sessions, starting each with
`redsun run` and reading what the other three print. This decision spans
that application and `redsun`, because the application calls the command
and depends on its output.

The command was first built on `typer`, in a version that was never
released, for a person at a terminal. Each report command printed text,
and JSON only when given `--json`. `typer` has no option with an optional
value, so the released `redsun --example [STYLE]` became the subcommand
`redsun example [STYLE]`, a breaking change for everyone using 0.18. `run`
took `--mock` and `--strict` as shortcuts for keys of the session file:

```bash
# before
redsun example napari
redsun check lab.yaml --json
redsun describe mylab controller --json
redsun run lab.yaml --mock
```

The commands are private for now, so the parts made for a person serve
nobody. A program reads no text output, needs no shortcut for a key it can
write in a last session file, and gains nothing from breaking `--example`.

## Decision

The command is one `argparse` parser with subparsers, and the commands for
tools print JSON only. Their contract with a tool is the committed JSON
Schemas under `schemas/reports/`, and each report names the release that
wrote it in `redsun_version`.

Each subparser registers the function that runs it, and `parse_args` fills a
namespace class that declares every value with its type, so each handler is
type-checked:

```python
class CommandArguments(argparse.Namespace):
    files: list[Path]
    handler: Callable[[CommandArguments], int]
    ...


checking = commands.add_parser("check", help="print whether the session ... would build, as JSON")
checking.add_argument("files", nargs="+", type=Path, metavar="FILE")
checking.set_defaults(handler=check)

arguments = cli_parser.parse_args(argv, namespace=CommandArguments())
return arguments.handler(arguments)
```

A report command writes one JSON object on standard output, as UTF-8
whatever the console's encoding, and nothing else; standard error is text
for people, and the exit code says what happened. `redsun_version` names
the release that wrote a report. A report's shape is fixed once a release
ships it; on `main` it may still change. Its schema sits in
`schemas/reports/<release>/`, the folder of the release that introduced the
shape, and changes in place until that release ships. The first change to a
shape after that adds a folder for the coming release, so a program reading
several releases picks the newest folder not newer than the
`redsun_version` it reads. A build that is not a release, such as
`0.19.1.dev3`, reads the newest folder, since its reports may already have
the coming release's shape. The schemas of the session file and the plugin
manifest sit beside them, one per format version at
`schemas/<kind>/v<version>.schema.json`, such as
`schemas/session-file/v1.schema.json`; each follows the models while its
version is current and stays as it is once the next version arrives. The
functions that build the reports stay private, and each command is a thin
wrapper over one.

The top level keeps `--version` and `--example [STYLE]` as 0.18 released
them. `run` loses `--mock` and `--strict`, and `describe` takes no argument:
it describes every installed plugin, and a tool picks the entries it needs
from the report:

```bash
# after
redsun --example napari
redsun check lab.yaml
redsun describe
redsun run lab.yaml
```

The commands are documented in the command-line reference under a warning
that they are not meant for public use, and listed in the help, so that
they can be made public later without new documentation.

Four other ways were weighed. Keeping `typer` as a dependency costs a
package for what the standard library does, and keeps the break of
`--example`:

```python
@app.command()
def check(
    files: Annotated[list[Path], typer.Argument(metavar="FILE")],
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None: ...
```

Moving `typer` to an extra leaves the `redsun` script installed in every
case, so without the extra it could only say which extra to install, and
every caller would have to handle a `redsun` with no commands:

```toml
[project.optional-dependencies]
cli = ["typer>=0.29,<0.30"]
```

Making the report functions public turns every function and model into API
kept stable for Python callers, while the reader is a program reading JSON
and the schemas already state what it reads:

```python
from redsun import check_report

report = check_report(["lab.yaml"])
```

A separate package would have to be released in step with `redsun`, since
its reports must match the `redsun` a session runs, and its commands read
`redsun`'s private modules anyway:

```bash
pip install redsun-tools
redsun-tools check lab.yaml
```

## Consequences

- Someone using 0.18 sees no change to `redsun --version` or
  `redsun --example`.
- A tool generates its report types from `schemas/reports/` and picks
  them by `redsun_version`, and its session-file and manifest types from
  `schemas/<kind>/v<version>.schema.json`, picked by `schema_version`.
- A change to the commands or their reports needs no changelog entry of its
  own while they stay private.
- `typer` is no longer a dependency of `redsun`.
