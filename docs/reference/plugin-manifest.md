---
icon: lucide/plug
---

# Plugin manifest

Every key a [manifest](../explanation/glossary.md#manifest) can hold.
[How plugins provide components](../explanation/plugins.md) explains what a
plugin is and how a session finds one.

The file is YAML, inside the package of the plugin. Its schema is published
as [`plugin-manifest.schema.json`](schemas/plugin-manifest.schema.json).

## Keys

Every key is optional. A key that is not in this table is refused.

| Key | Type | Default | Holds |
| --- | --- | --- | --- |
| `name` | text | none | the name of the entry point; a manifest whose `name` differs from it is left out |
| `schema_version` | number | `1.0` | the format the manifest is written for; this release reads `1.0`, and a manifest written for another format is left out |
| `devices` | mapping | empty | device classes, by id |
| `presenters` | mapping | empty | presenter classes, by id |
| `views` | mapping | empty | view classes, by id |
| `providers` | mapping | empty | classes that share values with the components, by id |
| `stacks` | mapping | empty | [stack](../explanation/glossary.md#stack) classes, each a presenter with its views, by id |
| `services` | mapping | empty | [services](#services) a session can launch, by id |
| `hooks` | mapping | empty | hook provider classes, by the short name a session file gives them; only `redsun`'s own manifest may have it, and a plugin's manifest with one is left out |

An entry of every group but `services` names a class, written
`module:ClassName`. You can write the class alone, or a mapping that holds it
with the [keys of an entry](#entries).

```yaml
devices:
  stage:
    class: "my_plugin.devices:MyStage"
    description: "Three-axis stage on a serial port."

presenters:
  motor: "my_plugin.presenters:MotorPresenter"

views:
  motor-view:
    class: "my_plugin.views:MotorView"
    title: "Stage panel"

stacks:
  motor-stack: "my_plugin.stacks:MotorStack"
```

## Entries

An entry written as a mapping:

| Key | Type | Default | Holds |
| --- | --- | --- | --- |
| `class` | text | required | the class, as `module:ClassName` |
| `description` | text | none | one line about the component, for a tool that lists what a plugin offers; `redsun` does not read it |
| `title` | text | none | views only: the text the window shows for the view |
| `suggested_service` | text | none | devices only: the id under `services` of the service the plugin ships for the device |
| `suggested_services` | mapping | none | devices only: the ids under `services` of the services the plugin ships for the device, by the constructor keyword each one's prefix fills |

A device gives `suggested_service` or `suggested_services`, not both, and a
manifest whose device names a service it does not list is left out. The
suggestion tells a tool which service to add with the device; the session
does not act on it, so a session file still declares each service it runs and
may link the device to any service. `redsun check` reports a device
`undecided` when its session entry neither links a service for the keyword nor
gives it a value, and `redsun describe` lists the suggestion.

```yaml
devices:
  board:
    class: "my_plugin.devices:MyBoard"
    suggested_service: board-ioc

services:
  board-ioc:
    module: my_plugin.iocs.board
    ready: "Server startup complete."
```

A view's title comes from the first of these that gives one: the session file
or the view's declaration, the manifest, the class's `title` attribute. A view
given none is titled by its name. A stack takes no `title`, since the window
shows the title of the stack's view.

## Services

An entry of `services`:

| Key | Type | Default | Holds |
| --- | --- | --- | --- |
| `description` | text | none | one line about the service, as for an [entry](#entries) |
| `module` | text | required | the module run as `python -m <module>` |
| `args` | list of text, or mapping | empty | the arguments after the module; a mapping is read as in the [session file](session-file.md) |
| `ready` | text | none | the line the service prints once it serves |
| `startup_timeout` | number | `15.0` | seconds the session waits for the `ready` line |
| `stop_timeout` | number | `10.0` | seconds each step of stopping waits |

A session file may give any of these keys but `description` for the same service, and what it
gives replaces what the manifest says.

```yaml
services:
  stage-ioc:
    module: my_plugin.iocs.stage
    ready: "Server startup complete."
```

## Entry point

A package registers its manifest in the group `redsun.plugins`. The name of
the entry point is the `plugin_name` a session file uses, and its value is the
path of the manifest within the package.

```toml
[project.entry-points."redsun.plugins"]
my-plugin = "redsun.yaml"
```
