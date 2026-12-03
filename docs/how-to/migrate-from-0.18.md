---
icon: lucide/arrow-right-left
---

# How to migrate from 0.18

Release 0.19 removes a device class that 0.18.5 deprecated. This page gives
the change your code may need. The
[changelog](../reference/changelog.md) lists everything else the release
changed.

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
