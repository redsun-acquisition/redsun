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
redsun [--version] [--example [STYLE]] [COMMAND ...]
```

| Option | What it does |
| --- | --- |
| `--version` | prints the installed version |
| `--example` | opens the example session in your platform's look |
| `--example STYLE` | opens the example session in the style named: `napari` or `qlementine` |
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
    their output may change between releases. Use them from your own scripts
    only if you are ready to follow those changes.

| Command | What it does |
| --- | --- |
| `plugins` | prints the installed [plugins](../explanation/glossary.md#plugin) and what each one offers |
| `describe` | prints the keys each installed device, presenter and view takes |
| `check FILE...` | prints whether the session the files describe would build, without building it |
| `run FILE...` | runs the session the files describe, with the frontend they name |

Each command has a help of its own, such as `redsun check --help`.

### `plugins`

`redsun plugins` reports which plugins this environment has. Its report adds
`plugins`, one object for each plugin whose
[manifest](../explanation/glossary.md#manifest) loaded, holding what the
manifest lists, and `frontends`, one object for each frontend a session file
can name:

```json
{
  "redsun_version": "0.19.0",
  "refusals": [],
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
  ],
  "frontends": [{"name": "qt", "status": "passed"}]
}
```

`plugin_name` and each `plugin_id` are what a
[session file](../explanation/glossary.md#session-file) writes to name an
entry. The distribution is named because its name can differ from the
plugin's: `mylab-devices` is what you install, and `mylab` is what a session
file names. A plugin whose manifest can't be read or is invalid is left out
of `plugins` and listed among the `refusals`, with `manifest` as its `kind`,
and the command still exits with 0.

A device whose [`suggested_services`](plugin-manifest.md#entries) names a
service its manifest doesn't list gives a `manifest` refusal too. Its `where`
is the plugin's name followed by the key path of the suggestion, such as
`mylab.devices.motor.suggested_services.prefix`, and the plugin is still
listed.

The command imports each frontend to find its `status`, `qt` included. A
frontend whose packages are missing, such as `qt` with no Qt binding
installed, is `failed`, with a `reason` saying why, and the command still
exits with 0.

### `describe`

`redsun describe` reports the keys a session-file entry takes for each
device, presenter and view of every installed plugin, and one JSON Schema of
a whole session file for this environment. It reads the constructors by
importing the classes of every installed plugin, so run it in the
environment the session runs in, and expect each installed plugin to add the
time its import takes. Its report adds `components`, one record for each device, presenter
and view, and `schema`. A record names its entry by `plugin_name` and
`plugin_id`, and its `definition` names, under the schema's `$defs`, the
schema of the keys its class takes. A program can draw a form from a
definition and check a whole file against `schema`. Shortened to the
`views` section and one view, a report reads:

```json
{
  "redsun_version": "0.19.0",
  "refusals": [],
  "components": [
    {
      "plugin_name": "mylab", "group": "views", "plugin_id": "panel",
      "class": "mylab.views:MyView", "status": "passed", "definition": "MyViewEntry"
    }
  ],
  "schema": {
    "title": "SessionFile", "type": "object",
    "properties": {
      "views": {
        "anyOf": [
          {
            "type": "object",
            "additionalProperties": {
              "allOf": [
                {"$ref": "#/$defs/ViewEntry"},
                {
                  "if": {
                    "properties": {
                      "plugin_name": {"const": "mylab"}, "plugin_id": {"const": "panel"}
                    },
                    "required": ["plugin_name", "plugin_id"]
                  },
                  "then": {"$ref": "#/$defs/MyViewEntry"}
                }
              ]
            }
          },
          {"type": "null"}
        ]
      }
    },
    "$defs": {
      "MyViewEntry": {
        "title": "MyViewEntry", "type": "object", "additionalProperties": false,
        "properties": {
          "rows": {"type": "integer", "minimum": 1, "default": 4, "title": "Rows"}
        },
        "required": ["plugin_name", "plugin_id"]
      }
    }
  }
}
```

The keys outside the entries, such as `session` and `frontend`, come from
the `redsun` of this environment. Every entry of `devices`, `presenters` and
`views` is checked against the keys every entry of its section takes, and an
entry whose `plugin_name` and `plugin_id` name a described class is also
checked against that class's definition. An entry naming no installed class,
or giving no plugin keys, stays open to any other key. Entries naming the
same class share its definition.

Which constructor parameters become keys follows the rules of
[ADR 42](../explanation/decisions/0042-a-component-s-parameters-are-described-by-a-generated-pydantic-model.md).
In a device's definition, a key that is neither `required`, nor has a
`default`, nor carries a note that its default cannot be written as JSON, is
one the entry gives itself or through `services`, and `redsun check` reports
it missing when neither gives it. In a presenter's or view's definition,
such a key is one the session may fill from a provider, so `redsun check`
reports the component `undecided` when the file does not give it. A
definition holds no rule between keys, such as a keyword given both directly
and through `services`; `redsun check` reports those.

A component the session couldn't build is `failed`, with a `reason`, and has
no `definition` when its class couldn't be imported or described. A
component's `notes` name each parameter its definition can't fully describe,
with the reason: a parameter without an annotation becomes a key that takes
any value, and a parameter whose default cannot be written as JSON has no
`default` in the definition and is not required. A plugin whose manifest
can't be read or is invalid is listed among the `refusals`, and the other
plugins are still described. A device suggesting a service its manifest
doesn't list gives the same refusal as in `plugins`, and its record leaves
that suggestion out of `suggested_services`. `redsun check` gives the verdict
on a whole session file, so `describe` exits with 0 whenever it prints its
report, refusals and failed components included.

### `check`

`redsun check FILE...` reports whether a session would build, without
building it. It reads the files with the code a build reads them with,
merged in the order given, but it starts no service, connects no device,
opens no window and writes no log file. It resolves each plugin and imports
each class, so it needs the same packages installed as the session would.

Its report adds `components`, one record for each component, service and
hook provider, and `lookups`, one for each name the files look up in
`layout`, `wiring`, `pairs` or a stack. Each record has a status:

| Status | Means |
| --- | --- |
| `passed` | it would be built, or found |
| `failed` | it would not, for one of these reasons: its plugin or class can't be found, its declaration is refused, its entry gives a key its class doesn't take or leaves out one the session can't fill, it names a service the session doesn't declare, a service or provider entry's plugin can't be found, a hook provider can't be built, a wiring path is malformed or names a component the session doesn't declare or won't build, a pair names such a component, or a `layout` name has no view to answer to |
| `undecided` | reading the classes can't settle it, such as a port a class doesn't declare, which may still be a member of a [`SignalGroup`][psygnal.SignalGroup] made when the component is built, or a key the entry leaves out whose type a provider of the session may share, where the build stops if none does |

```json
{
  "redsun_version": "0.19.0",
  "refusals": [
    {"kind": "value", "where": "presenters.p.workers", "message": "Input should be greater than or equal to 1"}
  ],
  "components": [
    {"name": "stage", "group": "devices", "plugin_name": "mylab", "plugin_id": "motor",
     "class": "mylab.devices:MyMotor", "status": "passed"}
  ],
  "lookups": [
    {"section": "wiring", "name": "camera.sig_frame -> viewer.show", "status": "undecided",
     "reason": "'camera' declares no signal 'sig_frame'; its signals: sig_done"}
  ]
}
```

A value that breaks the type or the limits its constructor declares is a
`value` refusal at its key path, and the component stays `passed`, because
the build hands the value on unchecked. A service gives its prefix as a
string, so a `services` entry that maps a service to a device key whose type
is a model is a `value` refusal too, at `services.<key>`. A session that can't be read, or a
presenter or view missing a key that stops the whole build, is a `session`
refusal: at the files in the first case, with `components` and `lookups`
empty, and at the entry's path in the second. `check` doesn't refuse a
suggestion of a service the manifest doesn't list, because the build never
reads it.

Because a check builds nothing, it can't see what a constructor checks
itself, what `setup` does, the members of a `SignalGroup`, the placements a
view gives through a property, or the services and device connections, which
never start.

### `run`

`redsun run FILE...` starts a session from its files, merged in the order
given, as [`Session.from_config`][redsun.Session.from_config] does, and the
[frontend](../explanation/glossary.md#frontend) the files name decides what
opens. It runs only a session that has a frontend: a file naming none exits
with 1 and lists the frontends installed.

| Option | What it does |
| --- | --- |
| `--log-level LEVEL` | sets the level the session logs at, such as `DEBUG` |
| `--profile start` or `--profile run` | profiles the session's start or its whole run, as [Profile a session](../how-to/profile-a-session.md) shows |
| `--profile-dir PATH` | names the folder the profile is written to |
| `--stop-on-stdin-close` | shuts the session down when its standard input closes, as [Stopping from the program that started it](#stopping-from-the-program-that-started-it) explains |

#### Stopping from the program that started it

With `--stop-on-stdin-close`, the program that starts the session, such as
a launcher with a stop button, stops it by closing the session's standard
input. The session then shuts down as it does when its window closes,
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
`describe` and `check` print. Every report starts with the same two keys:

| Key | Holds |
| --- | --- |
| `redsun_version` | the version of `redsun` that wrote the report |
| `refusals` | what the command refused, each with a `kind`, `where` it was found, a `message` and, when its cause has one, a `code`; empty when nothing is |

A refusal's `kind` is `manifest`, `value` or `session`. A later release may
add kinds this page doesn't list, so have your program treat a kind it
doesn't know like any other refusal.

A refusal, and a `failed` record among the `components` of `check`, may
carry a `code` naming its cause, so your program can act on the cause
without reading the message. The schemas give a code as a plain string, not
a fixed list, because a later release may add codes: have your program treat
a code it doesn't know as no code at all. This release writes five:

| Code | Carried by | Means |
| --- | --- | --- |
| `plugin-not-found` | a `failed` record of `check` | the plugin its entry names isn't installed, or the plugin's manifest lists no such id; a plugin that is installed but whose manifest was skipped gets no code, and the `manifest` refusal at its name says why |
| `frontend-unusable` | a `session` refusal of `check` | the frontend the files name is registered but can't be imported, such as `qt` without the packages of the `pyqt` or `pyside` extra; a frontend nothing registers gets no code |
| `schema-version-unsupported` | a `manifest` refusal, or the `value` refusal of `check` at `schema_version` | the manifest or the session file gives a whole number as `schema_version` that this `redsun` doesn't read; a `schema_version` that is no whole number, such as `"1"`, gets no code. Either way, `check` stops at the version of a session file and doesn't read its other keys |
| `keyword-missing` | a `failed` record of `check`, and the `session` refusal of a presenter or view whose missing key stops the build | the entry leaves out a key that nothing else gives |
| `key-not-taken` | a `failed` record of `check` | the entry gives a key its class doesn't take |

`redsun_version` names the release that wrote a report. A report's shape is
fixed once a release ships it; on `main` it may still change.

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
| 0 | the help, the version, the plugins or a description were printed, a check found nothing that failed, the window of the example or of `run` was closed, or `run` stopped because its standard input closed |
| 1 | a check reported a refusal or something that failed, the example or `run` could not start, the files name no frontend, standard input is neither a pipe nor a socket with `--stop-on-stdin-close`, or a release raised while the session shut down |
| 2 | an option, a style or a command `redsun` doesn't know, or a missing argument |

A Ctrl+C that nobody requested through standard input ends the process as
interrupted, as Python ends any program: on Linux and macOS it is killed by
`SIGINT`, which a shell shows as 130, and on Windows it exits with
`0xC000013A`.
