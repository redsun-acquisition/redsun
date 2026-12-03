---
icon: lucide/scale
---

# Architectural Decision Records

Each record states one decision about how `redsun` is built, in the format
[Michael Nygard](http://thinkrelevance.com/blog/2011/11/15/documenting-architecture-decisions)
describes: status, context, decision, consequences. An accepted record is
never edited; a later one replaces it.

Records up to 17 were written before release 0.14 and use the names of that
time: `AppContainer` and `QtAppContainer` are now `Session` and `QtSession`,
`redsun.containers` and `redsun.virtual` became the session layer, and
`redsun.experimental` was the session layer while it was being built.
[How to migrate from 0.13](../../how-to/migrate-from-0.13.md) lists every
renamed name.

- [1. Record architecture decisions](0001-record-architecture-decisions.md)
- [2. Storage dual-context redesign](0002-storage-dual-context-redesign.md) (superseded by 13)
- [3. Structural subtyping for presenters and views](0003-structural-subtyping-for-presenters-and-views.md) (superseded in part by 11)
- [4. Owner-scoped signal lookup](0004-owner-scoped-signal-lookup.md)
- [5. Culsans-backed psygnal async backend](0005-culsans-psygnal-async-backend.md)
- [6. Application-declared wiring](0006-application-declared-wiring.md)
- [7. Typed provider keys](0007-typed-provider-keys.md)
- [8. Container hooks and the build phase registry](0008-container-hooks-and-the-phase-registry.md) (superseded in part by 10)
- [9. Inherited and layered component configuration](0009-inherited-component-configuration.md)
- [10. Toolkit hook points](0010-toolkit-hook-points.md)
- [11. Tolerating a component that fails to build](0011-tolerating-a-component-that-fails-to-build.md)
- [12. Services and two connection levels](0012-services-and-two-connection-levels.md)
- [13. Acquisition storage belongs to the device](0013-acquisition-storage-belongs-to-the-device.md)
- [14. Typed session files and plugin manifests](0014-typed-session-files-and-manifests.md)
- [15. Collaborators arrive in `setup`](0015-collaborators-arrive-in-setup.md)
- [16. A component refused at declaration is skipped](0016-a-component-refused-at-declaration-is-skipped.md)
- [17. Questions read from the annotation](0017-questions-read-from-the-annotation.md)
- [18. Wire yields links](0018-wire-yields-links.md)
- [19. Copy plan progress from bluesky](0019-copy-plan-progress-from-bluesky.md)
- [20. A built-in positioner](0020-a-built-in-positioner.md)
- [21. A built-in light stack](0021-a-built-in-light-stack.md)
- [22. A built-in acquisition stack](0022-a-built-in-acquisition-stack.md)
- [23. Pairing two components](0023-pairing-two-components.md)
- [24. A plan widget for every parameter type it can return](0024-a-plan-widget-for-every-parameter-type-it-can-return.md)
- [25. A view's placement chosen per declaration](0025-a-views-placement-chosen-per-declaration.md)
- [26. Parameter limits from `annotated-types`, checked by `pydantic`](0026-parameter-limits-from-annotated-types.md)
- [27. A saved window layout gives way to a changed placement](0027-a-saved-window-layout-gives-way-to-a-changed-placement.md)
- [28. A session declares its first window layout](0028-a-session-declares-its-first-window-layout.md)
- [29. Keyboard shortcuts are declared by components](0029-keyboard-shortcuts-are-declared-by-components.md)
- [30. napari's styling is copied until napari publishes it](0030-napari-styling-is-copied-until-napari-publishes-it.md)
- [31. Hook points take several providers and tolerate one that fails](0031-hook-points-take-several-providers.md)
- [32. The qlementine style comes behind one extra per Qt binding](0032-the-qlementine-style-comes-behind-one-extra-per-binding.md)
- [33. Device trees: one index of every device](0033-device-trees-one-index-of-every-device.md)
- [34. A root device takes the prefixes of several services](0034-a-root-device-takes-the-prefixes-of-several-services.md)
- [35. A sharedbox transport answers writes in its boxes](0035-a-sharedbox-transport-answers-writes-in-its-boxes.md) (superseded in part by 39)
- [36. A stack is declared as one entry](0036-a-stack-is-declared-as-one-entry.md)
- [37. diwire is the session registry](0037-diwire-is-the-session-registry.md)
- [38. The session owns background computation](0038-the-session-owns-background-computation.md)
- [39. A sharedbox transport serves each attribute as one field](0039-a-sharedbox-transport-serves-each-attribute-as-one-field.md)
- [40. A view has a title apart from its name](0040-a-view-has-a-title-apart-from-its-name.md)
- [41. A view can sit in the status bar](0041-a-view-can-sit-in-the-status-bar.md)
- [42. Describe a component's parameters with a generated `pydantic` model](0042-a-component-s-parameters-are-described-by-a-generated-pydantic-model.md)
- [43. Make the `redsun` command print JSON for tools](0043-the-redsun-command-prints-json-for-tools.md)
- [44. Publish a remote API from presenters](0044-presenters-publish-a-remote-api.md)
- [45. Let the owner of a format decide how its models are written](0045-who-owns-a-format-decides-how-its-models-are-written.md)
