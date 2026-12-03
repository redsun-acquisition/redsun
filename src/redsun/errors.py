"""The exceptions a session raises."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

__all__ = [
    "BuildError",
    "ConfigurationError",
    "ConfigurationInUse",
    "HookError",
    "PluginError",
    "RegistrationError",
    "ShutdownError",
]


class BuildError(RuntimeError):
    """Raised when a session cannot finish its build.

    A strict session raises it for a component it could not build or set up.
    Every session raises it for two devices sharing a name, or for a device
    with none.
    """


class ConfigurationError(ValueError):
    """Raised when a session file, once its layers are merged, says what a session cannot.

    Parameters
    ----------
    sources
        The sources the configuration was read from, as the message names
        them: a file path, or `an inline mapping`.
    problems
        One line for each problem, as `section.key: what`.
    """

    def __init__(self, sources: Sequence[str], problems: Sequence[str]) -> None:
        lines = "\n".join(f"  {problem}" for problem in problems)
        super().__init__(f"Configuration ({', '.join(sources)}) is invalid:\n{lines}")
        self.sources = tuple(sources)
        """The sources the configuration was read from."""
        self.problems = tuple(problems)
        """One line for each problem, as `section.key: what`."""


class ConfigurationInUse(OSError):
    """Raised when a session is asked to write over a source it was built from."""

    def __init__(self, path: Path) -> None:
        super().__init__(f"{path} is a source this session was built from")
        self.path = path
        """The source the session was asked to write over."""


class HookError(RuntimeError):
    """Raised when a hook is declared wrongly or its provider cannot serve.

    A hook is declared wrongly when it names no class, a point the session
    does not call, a point another provider already takes, or the same
    provider and keys as another hook. A provider
    cannot serve when it cannot be imported or built, does not implement its
    hook point, or returns what the point cannot use.
    """


class PluginError(RuntimeError):
    """Raised when a configuration entry names a plugin, group or id that does not resolve."""


class RegistrationError(TypeError):
    """Raised when a key is registered a second time."""


class ShutdownError(RuntimeError):
    """Raised when a release raised while a running session shut down.

    The error the release raised is its cause.
    """
