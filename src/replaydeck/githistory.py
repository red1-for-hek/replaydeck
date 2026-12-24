"""Read runs as they were in another git commit."""

import subprocess
import tempfile
from pathlib import Path

from replaydeck.errors import ReplaydeckError, RunNotFoundError
from replaydeck.schema import Run
from replaydeck.store import CALLS_FILE, MANIFEST_FILE, RunStore, check_run_name


def names_at(ref: str, root: Path) -> list[str]:
    """Names of the runs that were committed at ``ref``."""
    listing = _git(root, "ls-tree", "-r", "--name-only", "-z", _checked(ref), "./").decode()
    paths = [Path(line) for line in listing.split("\0") if line]
    return sorted(
        path.parts[1]
        for path in paths
        if len(path.parts) == 3 and path.parts[0] == "runs" and path.name == MANIFEST_FILE
    )


def load_at(ref: str, name: str, root: Path) -> Run:
    """Load and check a run as it was committed at ``ref``."""
    check_run_name(name)
    if name not in names_at(ref, root):
        raise RunNotFoundError(f"no run named {name!r} at {ref!r}")
    with tempfile.TemporaryDirectory() as folder:
        store = RunStore(folder)
        store.path(name).mkdir(parents=True)
        for file in (CALLS_FILE, MANIFEST_FILE):
            content = _git(root, "show", f"{_checked(ref)}:./runs/{name}/{file}")
            (store.path(name) / file).write_bytes(content)
        return store.load(name)


def load_run(reference: str, root: Path) -> Run:
    """Load ``run-name``, or ``ref:run-name`` for the version in another commit."""
    ref, separator, name = reference.rpartition(":")
    return load_at(ref, name, root) if separator else RunStore(root).load(name)


def _checked(ref: str) -> str:
    if not ref or ref.startswith("-") or ":" in ref:
        raise ReplaydeckError(f"not a valid git reference: {ref!r}")
    return ref


def _git(root: Path, *arguments: str) -> bytes:
    """Run a read-only git command inside the folder that holds the runs."""
    if not root.is_dir():
        raise ReplaydeckError(f"{root} does not exist")
    try:
        result = subprocess.run(["git", *arguments], cwd=root, capture_output=True, check=False)  # noqa: S603, S607
    except FileNotFoundError as error:
        raise ReplaydeckError("git is not installed") from error
    if result.returncode:
        message = result.stderr.decode(errors="replace").strip()
        raise ReplaydeckError(f"git could not read the other version: {message}")
    return result.stdout
