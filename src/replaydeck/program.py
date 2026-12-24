"""Run the user's program inside this process, the way ``python`` would."""

import runpy
import sys
import traceback
from pathlib import Path

from replaydeck.errors import ReplaydeckError

type Program = tuple[bool, str, list[str]]


class ProgramFailedError(ReplaydeckError):
    """The program did not end successfully. A run being recorded is then partial."""

    def __init__(self, code: int, reason: str = "") -> None:
        super().__init__(f"the program failed with exit code {code}{reason and f' ({reason})'}")
        self.code = code


def parse_program(program: list[str]) -> Program:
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


def run_program(program: Program) -> None:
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
