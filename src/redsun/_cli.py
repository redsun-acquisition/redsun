"""The `redsun` command."""

from __future__ import annotations

import argparse
import logging
import os
import stat
import sys
import threading
from contextlib import contextmanager, suppress
from functools import partial
from importlib.resources import files
from pathlib import Path
from typing import TYPE_CHECKING

import yaml

from redsun import DesktopSession, Session, WebSession, __version__
from redsun.errors import BuildError, HookError

from ._check import check_report
from ._config import frontends
from ._describe import describe_report
from ._reports import plugins_report
from .session._profile import PROFILE_KINDS

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Sequence

    from ._reports import Report
    from .session._profile import ProfileKind


class CommandArguments(argparse.Namespace):
    """The parsed arguments of the `redsun` command."""

    example: str | None
    """The style `--example` names, an empty string for the platform's look, or `None` without `--example`."""

    web: bool
    """Whether `--example` serves the example over HTTP instead of opening a window."""

    command: str | None
    """The command named, such as `check`, or `None` when none is."""

    handler: Callable[[CommandArguments], int]
    """The function that runs the command named and returns the exit code."""

    files: list[Path]
    """The session files `check` and `run` merge, in the order given."""

    plugin: str
    """The plugin `describe` describes, as a session file names it."""

    log_level: str | None
    """The level `run` sets on the `redsun` logger, such as `DEBUG`; left as it is when `None`."""

    profile: ProfileKind | None
    """Whether `run` profiles the session's start or its whole run; no profile when `None`."""

    profile_dir: Path | None
    """The folder `run` writes the profile to, keeping every run; beside the logs, with the most recent runs kept, when `None`."""

    stop_on_stdin_close: bool
    """Whether `run` shuts the session down when its standard input closes."""


def styles() -> list[str]:
    """Return the short names of the styles `redsun` ships.

    They are read from `redsun`'s own manifest alone, so the command starts
    without looking at the plugins installed beside it.
    """
    text = files("redsun").joinpath("plugins.yaml").read_text(encoding="utf-8")
    return sorted(yaml.safe_load(text).get("hooks", {}))


def example_style(known: Sequence[str], name: str) -> str:
    """Return *name* if it is empty or one of *known*.

    Raises
    ------
    argparse.ArgumentTypeError
        If it is neither, listing the styles.
    """
    if name and name not in known:
        raise argparse.ArgumentTypeError(
            f"no style named {name!r}; choose from {', '.join(known)}"
        )
    return name


def parser() -> argparse.ArgumentParser:
    """Return the parser of the `redsun` command."""
    known = styles()
    cli_parser = argparse.ArgumentParser(
        prog="redsun",
        # argparse writes an optional command as if it were required
        usage="%(prog)s [-h] [--version] [--example [STYLE] [--web]] [COMMAND ...]",
        description="Run what redsun ships.",
    )
    cli_parser.add_argument("--version", action="version", version=__version__)
    cli_parser.add_argument(
        "--example",
        nargs="?",
        const="",
        type=partial(example_style, known),
        metavar="STYLE",
        help=(
            "open the example session, every built-in component over "
            f"simulated devices, in the style named ({', '.join(known)}), "
            "or in the platform's look when no style is named"
        ),
    )
    cli_parser.add_argument(
        "--web",
        action="store_true",
        help="with --example, serve the example over HTTP instead of opening a window",
    )
    commands = cli_parser.add_subparsers(dest="command", metavar="COMMAND")

    add_command(
        commands,
        "plugins",
        "print the installed plugins and what each one offers, as JSON",
        plugins,
    )
    describing = add_command(
        commands,
        "describe",
        "print the keys each device, presenter and view of a plugin takes, as JSON",
        describe,
    )
    describing.add_argument(
        "plugin", metavar="PLUGIN", help="the plugin, as a session file names it"
    )
    checking = add_command(
        commands,
        "check",
        "print whether the session the files describe would build, "
        "without building it, as JSON",
        check,
    )
    add_files(checking)
    running = add_command(
        commands,
        "run",
        "run the session the files describe, with the frontend they name",
        run,
    )
    add_files(running)
    running.add_argument(
        "--log-level",
        metavar="LEVEL",
        help="the level the session logs at, such as DEBUG",
    )
    running.add_argument(
        "--profile",
        choices=PROFILE_KINDS,
        help="profile the session's start, or its whole run",
    )
    running.add_argument(
        "--profile-dir",
        type=Path,
        metavar="PATH",
        help="the folder the profile is written to",
    )
    running.add_argument(
        "--stop-on-stdin-close",
        action="store_true",
        help=(
            "shut the session down when standard input, which must be a "
            "pipe or a socket, closes. A stop during the service start "
            "waits for it, up to each service's startup_timeout (15 s by "
            "default), then takes up to the stop_timeout of each service "
            "(10 s per step by default) plus each component's shutdown"
        ),
    )
    return cli_parser


def add_command(
    commands: argparse._SubParsersAction[argparse.ArgumentParser],
    name: str,
    text: str,
    handler: Callable[[CommandArguments], int],
) -> argparse.ArgumentParser:
    """Add the command *name*, which *handler* runs, saying *text* in the list of commands and in its own help."""
    command = commands.add_parser(name, help=text, description=text)
    command.set_defaults(handler=handler)
    return command


def add_files(command: argparse.ArgumentParser) -> None:
    """Give *command* the session files it merges."""
    command.add_argument(
        "files",
        nargs="+",
        type=Path,
        metavar="FILE",
        help="the session files, merged in the order given",
    )


def main(argv: Sequence[str] | None = None) -> int:
    """Run the `redsun` command with *argv*, the process's arguments for `None`, and return the exit code."""
    cli_parser = parser()
    arguments = cli_parser.parse_args(argv, namespace=CommandArguments())
    if arguments.example is not None and arguments.command is not None:
        cli_parser.error("argument --example: not allowed with a command")
    if arguments.web and arguments.example is None:
        cli_parser.error("argument --web: only allowed with --example")
    if arguments.web and arguments.example:
        cli_parser.error("argument --web: the example served over HTTP has no style")
    if arguments.web:
        return serve_example()
    if arguments.example is not None:
        return run_example(arguments.example)
    if arguments.command is None:
        cli_parser.print_help()
        return 0
    return arguments.handler(arguments)


def run_example(style: str) -> int:
    """Run the example session in *style*, the platform's look for an empty name.

    A session that starts ends the process when its window closes, so this
    returns only when the session could not start, with the exit code.
    """
    try:
        # a Qt binding comes with an extra, and the command exists without one
        from redsun.examples import ExampleApp, example_config  # noqa: PLC0415
    except ImportError as e:
        print(
            f"The example needs a window, and a Qt binding could not be loaded ({e}). "
            "If none is installed, install 'redsun[pyqt]' or 'redsun[pyside]'.",
            file=sys.stderr,
        )
        return 1
    try:
        ExampleApp(example_config(style or None)).run()
    except (BuildError, HookError, OSError) as e:
        print(f"The example could not start. {e}", file=sys.stderr)
        return 1


def serve_example() -> int:
    """Serve the example session over HTTP until Ctrl+C.

    A session that starts ends the process when it stops, so this returns
    only when the session could not start, with the exit code.
    """
    try:
        # the web frontend comes with an extra, and the command exists without one
        from redsun.examples._web import ExampleWeb  # noqa: PLC0415
    except ImportError as e:
        print(
            f"Serving the example needs the web frontend, which could not be loaded ({e}). "
            "If it is not installed, install 'redsun[fastapi]'.",
            file=sys.stderr,
        )
        return 1
    try:
        ExampleWeb().serve()
    except (BuildError, HookError, OSError, RuntimeError) as e:
        print(f"The example could not start. {e}", file=sys.stderr)
        return 1


@contextmanager
def quiet_logs() -> Generator[None, None, None]:
    """Raise the `redsun` logger above `ERROR` for the block, and put its level back after.

    The logger writes to standard output, which a report must have to itself,
    and the report already holds the failures it finds.
    """
    logger = logging.getLogger("redsun")
    level = logger.level
    logger.setLevel(logging.CRITICAL)
    try:
        yield
    finally:
        logger.setLevel(level)


def print_report(report: Report) -> None:
    """Print *report* on standard output as UTF-8 JSON, whatever the console's encoding."""
    sys.stdout.flush()
    sys.stdout.buffer.write(report.to_json().encode("utf-8") + b"\n")
    sys.stdout.buffer.flush()


def plugins(arguments: CommandArguments) -> int:
    """Print the installed plugins and what each one offers, and return 0."""
    with quiet_logs():
        report = plugins_report()
    print_report(report)
    return 0


def describe(arguments: CommandArguments) -> int:
    """Print the keys each device, presenter and view of a plugin takes, and return 1 on a problem or a failure."""
    with quiet_logs():
        report = describe_report(arguments.plugin)
    print_report(report)
    failed = any(c.status == "failed" for c in report.components)
    return 1 if report.problems or failed else 0


def check(arguments: CommandArguments) -> int:
    """Print whether the session the files describe would build, and return 1 on a problem or a failure."""
    with quiet_logs():
        report = check_report(arguments.files)
    print_report(report)
    failed = any(c.status == "failed" for c in report.components) or any(
        lookup.status == "failed" for lookup in report.lookups
    )
    return 1 if report.problems or failed else 0


def stdin_is_pipe() -> bool:
    """Return whether this process reads its standard input from a pipe or a socket."""
    try:
        mode = os.fstat(0).st_mode
    except OSError:
        return False
    return stat.S_ISFIFO(mode) or stat.S_ISSOCK(mode)


def stop_when_stdin_closes(
    session: Session, started: threading.Event, requested: threading.Event
) -> None:
    """Ask *session* to stop once standard input ends or fails, dropping what it reads before.

    The stop waits for *started*, which the thread starting this one sets.
    """
    # a read error means the program at the other end is gone, as an end does
    with suppress(OSError):
        while os.read(0, 65536):
            pass
    # an interrupt landing while the starting thread waits in Thread.start
    # leaves its lock unlocked and surfaces as RuntimeError, not as itself
    started.wait()
    requested.set()
    session.request_stop()


def run(arguments: CommandArguments) -> int:
    """Run the session the files describe, with the frontend they name, and return the exit code."""
    if arguments.stop_on_stdin_close and not stdin_is_pipe():
        print(
            "--stop-on-stdin-close needs standard input to be a pipe or a "
            "socket from the program that starts the session; it is a "
            "terminal, a file, the null device or missing.",
            file=sys.stderr,
        )
        return 1
    requested = threading.Event()
    try:
        session = Session.from_config(
            arguments.files,
            log_level=arguments.log_level,
            profile=arguments.profile,
            profile_dir=arguments.profile_dir,
        )
        if not isinstance(session, DesktopSession | WebSession):
            print(
                "The session names no frontend, so it has nothing to show. Name "
                f"one with the 'frontend' key: {', '.join(sorted(frontends()))}.",
                file=sys.stderr,
            )
            return 1
        if arguments.stop_on_stdin_close:
            started = threading.Event()
            threading.Thread(
                target=stop_when_stdin_closes,
                args=(session, started, requested),
                name="stdin-stop",
                daemon=True,
            ).start()
            started.set()
        if isinstance(session, WebSession):
            session.serve()
        session.run()
    # a bad file or a failed build raises one of these; anything else is a bug,
    # and catching `Exception` would print it as one line and hide its traceback
    except (BuildError, HookError, ImportError, OSError, TypeError, ValueError) as e:
        print(f"The session could not start. {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        # the stop asked for while the session was building; a Ctrl+C
        # nobody asked for through stdin ends as before
        if not requested.is_set():
            raise
    return 0
