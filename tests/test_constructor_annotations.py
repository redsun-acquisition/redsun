"""Tests for reading the annotations of a component's constructor."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, ClassVar

from redsun import AsDevice, AsPresenter, Session
from tests.sdk.mocks import Stage
from tests.shadowed_positioner import ShadowedPositioner

if TYPE_CHECKING:
    import pytest

    from redsun.registry import DeviceMapping as HiddenMapping
    from redsun.testing import BuildSession


class Hidden:
    """A presenter asking for a type its module imports only for type checking."""

    def __init__(self, name: str, *, devices: HiddenMapping) -> None:
        self.name = name


class Unreadable:
    """A presenter whose annotation names an attribute its class lacks."""

    def __init__(self, name: str, *, offset: Hidden.nowhere) -> None:  # type: ignore[name-defined]
        self.name = name


class ShadowedLab(Session):
    config: ClassVar[dict[str, Any]] = {"session": "shadowed-lab"}

    stage: AsDevice[Stage]
    positioner: AsPresenter[ShadowedPositioner]


class UnreadableLab(Session):
    config: ClassVar[dict[str, Any]] = {"session": "unreadable-lab"}

    unreadable: AsPresenter[Unreadable]


class HiddenLab(Session):
    config: ClassVar[dict[str, Any]] = {"session": "hidden-lab"}

    hidden: AsPresenter[Hidden]


def test_an_inherited_field_resolves_in_the_module_declaring_it(
    build: BuildSession,
) -> None:
    """Inject an inherited field by its type, not by a same-named one of the subclass."""
    session = build(ShadowedLab)

    assert set(session.positioner.axes) == {"stage-axis"}


def test_a_type_imported_only_for_type_checking_is_reported(
    build: BuildSession, caplog: pytest.LogCaptureFixture
) -> None:
    """Skip a component whose annotation names a type absent at runtime, and say which."""
    session = build(HiddenLab)

    assert dict(session.presenters) == {}
    assert "'HiddenMapping' is not available at runtime" in caplog.text


def test_an_annotation_that_fails_when_evaluated_skips_the_component(
    build: BuildSession, caplog: pytest.LogCaptureFixture
) -> None:
    """Skip a component whose annotation raises when evaluated, rather than stopping the build."""
    session = build(UnreadableLab)

    assert dict(session.presenters) == {}
    assert "an annotation fails: type object 'Hidden' has no attribute 'nowhere'" in (
        caplog.text
    )
