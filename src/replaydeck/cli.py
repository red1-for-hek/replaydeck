"""The ``replaydeck`` command.

Exit codes: 0 success, 1 drift or a requested difference, 2 a usage or file problem. When a
recorded or replayed program exits with its own code, that code is returned.
"""

import argparse
import json
import runpy
import sys
import traceback
import warnings
from collections.abc import Sequence
from pathlib import Path

from replaydeck import __version__
from replaydeck.diff import diff_runs, render_text
from replaydeck.errors import DriftError, PartialRunError, ReplaydeckError, UnsafeReplayWarning
from replaydeck.jsondiff import printable
from replaydeck.record import record
from replaydeck.replay import replay
from replaydeck.schema import CallRecord, Run
from replaydeck.store import DEFAULT_ROOT, RunStore


def main(argv: Sequence[str] | None = None) -> int:
    """Run one command and return its exit code."""
    _use_utf8_output()
    arguments = _parser().parse_args(argv)
    try:
        code: int = arguments.command(arguments)
        return code
    except ReplaydeckError as error:
        is_drift = isinstance(error, DriftError) and not isinstance(error, PartialRunError)
        print(f"replaydeck: {'drift: ' if is_drift else ''}{error}", file=sys.stderr)
        for note in getattr(error, "__notes__", []):
            print(note, file=sys.stderr)
        if isinstance(error, ProgramFailedError):
            return error.code
        return 1 if isinstance(error, DriftError) else 2


def _use_utf8_output() -> None:
    """Recorded text can be in any language, which older Windows consoles cannot print."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="replaydeck", description="Record, replay and compare LLM and agent runs."
    )
    parser.add_argument("--version", action="version", version=f"replaydeck {__version__}")
    commands = parser.add_subparsers(required=True, metavar="COMMAND")

    shared = argparse.ArgumentParser(add_help=False)
    shared.add_argument(
        "--root", default=DEFAULT_ROOT, type=Path, help="folder with runs (default: .replaydeck)"
    )
    command = commands.add_parser(
        "record", parents=[shared], help="run a Python program and record its calls"
    )
    command.add_argument("run", help="name for the new run")
    command.add_argument("--overwrite", action="store_true", help="replace an existing run")
    command.add_argument(
        "--meta", action="append", default=[], metavar="KEY=VALUE", help="note stored with the run"
    )
    _add_program(command)
    command.set_defaults(command=_record)

    command = commands.add_parser(
        "replay", parents=[shared], help="run a program again using recorded answers"
    )
    command.add_argument("run", help="name of the recorded run")
    command.add_argument(
        "--fuzzy", action="store_true", help="report changed requests instead of stopping"
    )
    command.add_argument(
        "--live-tools",
        action="store_true",
        help="UNSAFE: run tools for real, repeating emails, payments, deletions and so on",
    )
    _add_program(command)
    command.set_defaults(command=_replay)

    command = commands.add_parser(
        "diff", parents=[shared], help="show where the behavior of two runs diverged"
    )
    command.add_argument("a", help="first run, usually the baseline")
    command.add_argument("b", help="second run")
    command.add_argument("--json", action="store_true", help="print the report as JSON")
    command.add_argument(
        "--exit-code",
        action="store_true",
        help="return 1 if the runs diverged or could not be fully compared",
    )
    command.set_defaults(command=_diff)

    command = commands.add_parser(
        "inspect", parents=[shared], help="list runs, or check and show one run"
    )
    command.add_argument("run", nargs="?", help="run to show; leave out to list all runs")
    command.add_argument("--json", action="store_true", help="print the run as JSON")
    command.set_defaults(command=_inspect)
    return parser


def _add_program(command: argparse.ArgumentParser) -> None:
    """Take everything after the run name as the program, so its own options are left alone."""
    command.add_argument(
        "program",
        nargs=argparse.REMAINDER,
        metavar="PROGRAM ...",
        help="a Python script, or -m and a module, followed by its own arguments",
    )


def _record(arguments: argparse.Namespace) -> int:
    metadata: dict[str, str] = {}
    for item in arguments.meta:
        key, separator, value = item.partition("=")
        if not separator or not key:
            raise ReplaydeckError(f"--meta needs KEY=VALUE, not {item!r}")
        metadata[key] = value
    program = _parse_program(arguments.program)
    with record(
        arguments.run, root=arguments.root, overwrite=arguments.overwrite, metadata=metadata
    ):
        _run_program(program)
    count = RunStore(arguments.root).load(arguments.run).manifest.call_count
    print(f"replaydeck: recorded {count} call(s) as {arguments.run!r}", file=sys.stderr)
    return 0


def _replay(arguments: argparse.Namespace) -> int:
    program = _parse_program(arguments.program)
    if arguments.live_tools:
        print(
            "replaydeck: WARNING: --live-tools runs tools for real and repeats their side effects",
            file=sys.stderr,
        )
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UnsafeReplayWarning)  # the message above is clearer here
        with replay(
            arguments.run,
            root=arguments.root,
            mode="fuzzy" if arguments.fuzzy else "strict",
            live_tools=arguments.live_tools,
        ) as session:
            if session.run.partial:
                print(f"replaydeck: {session.describe_partial()}", file=sys.stderr)
            _run_program(program)
    for drift in session.drifts:
        print(f"replaydeck: drift at call #{drift.seq}: {drift.message}", file=sys.stderr)
    count = len(session.run.calls)
    print(f"replaydeck: replayed {arguments.run!r} ({count} call(s))", file=sys.stderr)
    return 0


def _diff(arguments: argparse.Namespace) -> int:
    store = RunStore(arguments.root)
    diff = diff_runs(store.load(arguments.a), store.load(arguments.b))
    print(diff.model_dump_json(indent=2) if arguments.json else render_text(diff))
    return int(arguments.exit_code and (diff.diverged or not diff.comparable))


def _inspect(arguments: argparse.Namespace) -> int:
    store = RunStore(arguments.root)
    if arguments.run is None:
        names = store.names()
        lines = [
            f"{name}  (partial)" if store.status(name) == "partial" else name for name in names
        ]
        print(json.dumps(names) if arguments.json else "\n".join(lines) or "No runs yet.")
        return 0
    run = store.load(arguments.run)
    if arguments.json:
        print(json.dumps(run.model_dump(), indent=2))
    else:
        print(_describe_run(run))
    return 0


def _describe_run(run: Run) -> str:
    manifest = run.manifest
    partial = [
        f"  PARTIAL     stopped after {len(run.calls)} completed call(s): {_clean(run.stop_reason)}"
    ]
    if run.after_gap:
        partial.append(
            f"  gap         call #{len(run.calls)} never finished; replay and diff ignore the "
            "calls marked with * because their order is not certain"
        )
    lines = [
        f"{manifest.run}  (integrity check passed)",
        f"  created     {manifest.created_at} with replaydeck {manifest.replaydeck_version}",
        f"  models      {_clean(', '.join(manifest.models) or 'none')}",
        f"  tokens      {manifest.usage.input_tokens} in / {manifest.usage.output_tokens} out",
        f"  redactions  {sum(manifest.redactions.values())} {manifest.redactions or ''}".rstrip(),
    ]
    lines += [f"  {_clean(key)}={_clean(value)}" for key, value in manifest.metadata.items()]
    if run.partial:
        lines[1:1] = partial
    calls = [_describe_call(call) for call in run.calls]
    calls += [f"* {_describe_call(call)}" for call in run.after_gap]
    return "\n".join([*lines, "", *calls])


def _describe_call(call: CallRecord) -> str:
    """Show one call on one line."""
    retry = f" (attempt {call.attempt})" if call.attempt > 1 else ""
    if call.kind == "tool":
        request = _shorten(printable(call.request.get("arguments")))
        outcome = call.outcome.model_dump()
        result = _shorten(printable(outcome.get("value", outcome.get("error"))))
        return f"#{call.seq} tool   {_clean(call.name)} {request} -> {result}"
    if call.failed or call.summary is None:
        outcome = call.outcome.model_dump()
        return f"#{call.seq} model  {call.name}{retry} -> {_shorten(printable(outcome))}"
    tools = ", ".join(tool.name for tool in call.summary.tool_calls)
    answer = f"calls {_clean(tools)}" if tools else _shorten(printable(call.summary.text))
    return f"#{call.seq} model  {_clean(call.summary.model or call.name)}{retry} -> {answer}"


def _clean(text: str) -> str:
    return printable(text)[1:-1]


def _shorten(text: str, width: int = 100) -> str:
    return text if len(text) <= width else text[: width - 3] + "..."


class ProgramFailedError(ReplaydeckError):
    """The program did not end successfully. A run being recorded is then partial."""

    def __init__(self, code: int, reason: str = "") -> None:
        super().__init__(f"the program failed with exit code {code}{reason and f' ({reason})'}")
        self.code = code


def _parse_program(program: list[str]) -> tuple[bool, str, list[str]]:
    """Return whether it is a module, its name or path, and its arguments.

    This is checked before a session starts, so that a typing mistake does not leave an empty run.
    """
    if program and program[0] == "--":
        program = program[1:]
    is_module = bool(program) and program[0] == "-m"
    target, *arguments = program[1:] if is_module else program or [""]
    if target.startswith("-"):
        raise ReplaydeckError(f"put replaydeck options such as {target} before the run name")
    if not target or (not is_module and not Path(target).is_file()):
        raise ReplaydeckError(f"program not found: {target or '(none given)'}")
    return is_module, target, arguments


def _run_program(program: tuple[bool, str, list[str]]) -> None:
    """Run a script or module inside this process, as ``python`` would.

    Drift is passed on unchanged, so that the session can report it.
    """
    is_module, target, arguments = program
    old_argv, old_path = sys.argv, list(sys.path)
    sys.argv = [target, *arguments]
    sys.path.insert(0, str(Path.cwd() if is_module else Path(target).resolve().parent))
    try:
        if is_module:
            runpy.run_module(target, run_name="__main__", alter_sys=True)
        else:
            runpy.run_path(target, run_name="__main__")
    except SystemExit as error:
        if code := _exit_code(error):
            raise ProgramFailedError(code) from error
    except ReplaydeckError:
        raise
    except Exception as error:
        traceback.print_exc()
        raise ProgramFailedError(1, f"{type(error).__name__}: {error}") from error
    finally:
        sys.argv, sys.path[:] = old_argv, old_path


def _exit_code(error: SystemExit) -> int:
    """Interpret ``sys.exit(...)`` the way Python does: text is printed and means failure."""
    if error.code is None or isinstance(error.code, int):
        return error.code or 0
    print(error.code, file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
