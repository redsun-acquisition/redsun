---
icon: lucide/terminal
---

# The `redsun` command

When you install `redsun`, you also get the `redsun` command, a program you
run from a terminal. You use it to open the example session or to print the
installed version. Its other commands are for a program that manages
sessions, which [Commands for tools](#commands-for-tools) describes.
`python -m redsun` runs the same command, for an environment whose scripts
are not on the path.

```bash
redsun [--version] [--example [STYLE] [--web]] [COMMAND ...]
```

| Option | What it does |
| --- | --- |
| `--version` | prints the installed version |
| `--example` | opens the example session in your platform's look |
| `--example STYLE` | opens the example session in the style named: `napari` or `qlementine` |
| `--example --web` | serves the example session over HTTP on `127.0.0.1:8000` instead of opening a window, until Ctrl+C |
| none | prints the help, which lists the options and the commands |

## The example session

The example is a [`QtSession`][redsun.qt.QtSession] holding every component
`redsun` ships: the acquisition, positioner, lights and log views, with
their presenters. A stage with two axes, a focus axis, a laser and an LED
stand in for hardware, so nothing outside the process moves. One plan,
`walk`, sends the focus to a few positions in turn with a pause after each,
and holds it locked while it runs. The log view is a tab in the centre of
the window, and the other views are docked around it. The session class and
the function making its configuration are in `redsun.examples`.

The example needs a Qt binding, which the `pyqt` and `pyside` extras install.
Without one the command says which extra to install and exits with 1. It
exits with 1 as well when the session cannot be built, and prints the
reason.

It is a session like any other, named `redsun-example`, so it writes its
[log files](log-files.md) where every session does.

With `--web`, the same devices and presenters are built on
[`FastAPISession`][redsun.fastapi.FastAPISession], with no views. The
positioner and the lights are served as routes under `/api`, and
`http://127.0.0.1:8000/docs` lists them;
[How to serve a session over the web](../how-to/serve-a-session-over-the-web.md)
explains the routes. This needs the `fastapi` extra and no Qt binding.
Without the extra the command says which extra to install and exits with 1,
and it exits with 1 as well when the session cannot start, such as when the
port is in use.

::: redsun.examples.ExampleApp
    options:
      show_root_heading: true

::: redsun.examples.example_config
    options:
      show_root_heading: true

## Commands for tools

A program that manages sessions, such as a launcher that starts them and
draws a form for each component, runs these commands and reads what they
print. Three of them print a [report](#reports), and `run` starts a session.

!!! warning "Not meant for public use"

    These commands serve a program that manages sessions. Their options and
    their output may change between releases, and a report's `format` says
    when its output changed. Use them from your own scripts only if you are
    ready to follow those changes.

| Command | What it does |
| --- | --- |
| `plugins` | prints the installed [plugins](../explanation/glossary.md#plugin) and what each one offers |
| `describe PLUGIN` | prints the keys each device, presenter and view of a plugin takes |
| `check FILE...` | prints whether the session the files describe would build, without building it |
| `run FILE...` | runs the session the files describe, with the frontend they name |

Each command has a help of its own, such as `redsun check --help`.

### `plugins`

`redsun plugins` reports which plugins this environment has. Its report adds
`plugins`, one object for each plugin whose
[manifest](../explanation/glossary.md#manifest) was read without a problem,
holding what the manifest lists:

```json
{
  "redsun": "0.19.0",
  "format": 1,
  "problems": [],
  "plugins": [
    {
      "plugin_name": "mylab",
      "distribution": "mylab-devices",
      "version": "1.2.0",
      "entries": [
        {"group": "devices", "plugin_id": "motor", "class": "mylab.devices:MyMotor"},
        {"group": "services", "plugin_id": "stage-ioc", "module": "mylab.iocs.stage"}
      ]
    }
  ]
}
```

`plugin_name` and each `plugin_id` are what a
[session file](../explanation/glossary.md#session-file) writes to name an
entry. The distribution is named because its name can differ from the
plugin's: `mylab-devices` is what you install, and `mylab` is what a session
file names. A plugin whose manifest can't be read or is invalid is left out
of `plugins` and listed among the `problems`, with `manifest` as its `kind`,
and the command still exits with 0.

### `describe`

`redsun describe PLUGIN` reports the keys a session-file entry takes for each
device, presenter and view of a plugin. It imports the plugin's classes and
reads their constructors, so run it in the environment the session runs in.
Its report adds `plugin_name` and `components`, and each component holds the
JSON Schema of the keys its entry takes, as `schema`, so a program can draw a
form from it and check an entry against it:

```json
{
  "redsun": "0.19.0",
  "format": 1,
  "problems": [],
  "plugin_name": "mylab",
  "components": [
    {
      "group": "presenters", "plugin_id": "controller",
      "class": "mylab.controllers:MyController", "status": "passed",
      "schema": {
        "title": "MyControllerEntry", "type": "object", "additionalProperties": false,
        "properties": {
          "plugin_name": {"const": "mylab"}, "plugin_id": {"const": "controller"},
          "step": {"type": "number", "exclusiveMinimum": 0, "default": 1.0,
                   "title": "Step", "unit": "um"}
        },
        "required": ["plugin_name", "plugin_id"]
      },
      "session": [{"name": "devices", "type": "redsun.DeviceMapping", "required": true, "file": false}]
    }
  ]
}
```

Which constructor parameters become keys and which the session fills by
itself follows the rules of
[ADR 42](../explanation/decisions/0042-a-component-s-parameters-are-described-by-a-generated-pydantic-model.md).
A component the session couldn't build is `failed`, with a `reason`, and has
no `schema` when its class couldn't be imported.

### `check`

`redsun check FILE...` reports whether a session would build, without
building it. It reads the files with the code a build reads them with,
merged in the order given, but it starts no service, connects no device,
opens no window and writes no log file. It resolves each plugin and imports
each class, so it needs the same packages installed as the session would.

Its report adds `components`, one record for each component, service and
hook provider, `lookups`, one for each name the files look up in `layout`,
`wiring`, `pairs` or a stack, and `skipped`, what the check can't look at.
Each record has a status:

| Status | Means |
| --- | --- |
| `passed` | it would be built, or found |
| `failed` | it would not, for one of these reasons: its plugin or class can't be found, its declaration is refused, its entry gives a key its class doesn't take or leaves out one the session can't fill, it names a service the session doesn't declare, a service or provider entry's plugin can't be found, a hook provider can't be built, a wiring path is malformed or names a component the session doesn't declare or won't build, a pair names such a component, or a `layout` name has no view to answer to |
| `undecided` | reading the classes can't settle it, such as a port a class doesn't declare, which may still be a member of a [`SignalGroup`][psygnal.SignalGroup] made when the component is built, a key the entry leaves out whose type a provider of the session may share, where the build stops if none does, or a device that links no service for a keyword its plugin suggests a service for and gives no value for it |

```json
{
  "redsun": "0.19.0",
  "format": 1,
  "problems": [
    {"kind": "value", "where": "presenters.p.workers", "message": "Input should be greater than or equal to 1"}
  ],
  "components": [
    {"name": "stage", "group": "devices", "plugin_name": "mylab", "plugin_id": "motor",
     "class": "mylab.devices:MyMotor", "status": "passed"}
  ],
  "lookups": [
    {"section": "wiring", "name": "camera.sig_frame -> viewer.show", "status": "undecided",
     "reason": "'camera' declares no signal 'sig_frame'; its signals: sig_done"}
  ],
  "skipped": ["what a constructor checks itself", "what setup does"]
}
```

A value that breaks the type or the limits its constructor declares is a
`value` problem at its key path, and the component stays `passed`, because
the build hands the value on unchecked. A session that can't be read, or a
presenter or view missing a key that stops the whole build, is a `session`
problem: at the files in the first case, with `components` and `lookups`
empty, and at the entry's path in the second.

### `run`

`redsun run FILE...` starts a session from its files, merged in the order
given, as [`Session.from_config`][redsun.Session.from_config] does, and the
[frontend](../explanation/glossary.md#frontend) the files name decides what
opens. A Qt session opens its window. A web session, such as one naming
`fastapi`, serves its API until Ctrl+C, as
[`FastAPISession.serve`][redsun.fastapi.FastAPISession.serve] does, and
exits with 0 when it stops. It runs only a session that has a frontend: a
file naming none exits with 1 and lists the frontends installed.

| Option | What it does |
| --- | --- |
| `--log-level LEVEL` | sets the level the session logs at, such as `DEBUG` |
| `--profile start` or `--profile run` | profiles the session's start or its whole run, as [Profile a session](../how-to/profile-a-session.md) shows |
| `--profile-dir PATH` | names the folder the profile is written to |
| `--stop-on-stdin-close` | shuts the session down when its standard input closes, as [Stopping from the program that started it](#stopping-from-the-program-that-started-it) explains |

#### Stopping from the program that started it

With `--stop-on-stdin-close`, the program that starts the session, such as
a launcher with a stop button, stops it by closing the session's standard
input. The session then shuts down as it does when its window closes or,
for a web session, on Ctrl+C,
giving back every [release](../explanation/glossary.md#release) it took, so
the [services](../explanation/glossary.md#service) it launched stop too.
Nobody may be there to answer, so the session asks nothing: it skips the
unsaved-changes prompt and the `confirm_close`
[hook](../explanation/glossary.md#hook). A stop that arrives while the
session is still building gives back what the finished steps took.

Standard input has to be a pipe or a socket from that program. The command
refuses a terminal, a file, the null device or a missing standard input at
once and exits with 1, so a launcher's mistake doesn't look like a session
that vanished. Whatever the program writes before closing it is read and
dropped.

A stop that arrives while the services start first waits for the starts
under way, up to each service's `startup_timeout`, 15 seconds by default.
After that it takes up to the `stop_timeout` of each service the session
launched, 10 seconds per step by default, plus each component's `shutdown`:
at most 5 seconds for an async one, and as long as it runs for a plain one.
A launcher that kills the process sooner skips what is left of the shutdown.

## Reports

A [report](../explanation/glossary.md#report) is the JSON object `plugins`,
`describe` and `check` print. Every report starts with the same three keys:

| Key | Holds |
| --- | --- |
| `redsun` | the version of `redsun` that wrote the report |
| `format` | the format of the report |
| `problems` | what the command found wrong, each with a `kind`, `where` it was found and a `message`; empty when nothing is |

`format` tells your program whether it can still read the report. It goes
up when a key is removed or changes meaning, or when a status changes
meaning for the same input. Adding a key leaves it as it is, so write your
program to skip the keys it doesn't know.

| `format` | First release | What changed |
| --- | --- | --- |
| 1 | 0.19.0 | the first format |

Each report has a JSON Schema, a file that says exactly which keys the report
can hold and what each one means. They are published as
[`plugins-report.schema.json`](schemas/plugins-report.schema.json),
[`describe-report.schema.json`](schemas/describe-report.schema.json) and
[`check-report.schema.json`](schemas/check-report.schema.json), written in
JSON Schema 2020-12.

## Output

A report goes to standard output as one JSON object followed by a newline,
encoded as UTF-8 whatever the console's encoding, and nothing else is
printed there. Standard error carries text for people: the usage when an
argument is wrong, and the reason when the example or a session can't
start. Don't parse it; read the exit code instead.

## Exit codes

| Code | When |
| --- | --- |
| 0 | the help, the version or the plugins were printed, a description or a check found nothing that failed, the window of the example or of `run` was closed, `run` stopped because its standard input closed, or the served example or a web session `run` serves was stopped with Ctrl+C |
| 1 | a description or a check found a problem or something that failed, the example or `run` could not start, the extra the example needs is not installed, the files name no frontend, standard input is neither a pipe nor a socket with `--stop-on-stdin-close`, or a release raised while the session shut down |
| 2 | an option, a style or a command `redsun` doesn't know, a missing argument, or `--web` with a style or without `--example` |

A Ctrl+C that nobody requested through standard input ends a Qt session's
process as interrupted, as Python ends any program: on Linux and macOS it is killed by
`SIGINT`, which a shell shows as 130, and on Windows it exits with
`0xC000013A`.
