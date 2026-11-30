---
icon: lucide/arrow-right-left
---

# How to migrate from 0.18

Release 0.19 changes how you open the example session from a terminal, and
removes a device class that 0.18.5 deprecated. This page gives the changes
your code, scripts or notes may need. The
[changelog](../reference/changelog.md) lists everything else the release
changed.

## The example is a subcommand

The [`redsun` command](../reference/command-line.md) now takes a subcommand
that says what it should do, and opening the example session is the first of
them. The option `--example` is gone, so write
`example` in its place, with the [style](choose-a-style.md) after it as
before:

```bash
# 0.18
redsun --example
redsun --example napari

# now
redsun example
redsun example napari
```

`redsun --version` is unchanged, and `redsun` with nothing after it still
prints the help, which now lists the subcommands.

## Deprecated

`redsun` 0.18.5 deprecates `AllServed` from `redsun.device.sharedbox`, and
0.19.0 removes it. Declare a `BoxDeviceMap[Device]` in its place and
[read each part by key](serve-over-sharedbox.md#read-a-part-by-key). To the
type checker each entry is a `Device`, so narrow it before you write to it:

```python
# 0.18
detector: AllServed
await stage.detector.gain.set(4)

# now
detector: BoxDeviceMap[Device]
gain = stage.detector["gain"]
if isinstance(gain, SignalRW):
    await gain.set(4)
```
