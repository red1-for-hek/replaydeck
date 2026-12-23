"""Read and write runs as plain files. See docs/adr/ADR-001-run-format.md."""

import json
import re
import shutil
import tempfile
from pathlib import Path

from pydantic import ValidationError

from replaydeck.errors import IntegrityError, ReplaydeckError, RunExistsError, RunNotFoundError
from replaydeck.hashing import outcome_hash, request_hash, run_hash, to_json
from replaydeck.schema import SCHEMA_VERSION, CallRecord, Run, RunManifest

DEFAULT_ROOT = Path(".replaydeck")
CALLS_FILE = "calls.jsonl"
MANIFEST_FILE = "manifest.json"

_RUN_NAME = re.compile(r"[a-z0-9]([a-z0-9._-]{0,98}[a-z0-9_-])?")
_WINDOWS_RESERVED = re.compile(r"(con|prn|aux|nul|com\d|lpt\d)(\..*)?")


def check_run_name(name: str) -> str:
    """Return the name if it is a safe folder name on every system, otherwise raise."""
    if not _RUN_NAME.fullmatch(name) or _WINDOWS_RESERVED.fullmatch(name):
        raise ReplaydeckError(
            f"invalid run name {name!r}: use lowercase letters, digits, '.', '_' and '-', "
            "starting with a letter or digit (100 characters at most)"
        )
    return name


class RunStore:
    """A folder of runs, by default ``.replaydeck`` in the current directory."""

    def __init__(self, root: str | Path = DEFAULT_ROOT) -> None:
        self.root = Path(root)

    def path(self, name: str) -> Path:
        """Folder of one run. The name is checked, so it can never point outside the store."""
        return self.root / "runs" / check_run_name(name)

    def exists(self, name: str) -> bool:
        return self.path(name).exists()

    def names(self) -> list[str]:
        """Names of all complete runs, sorted."""
        return sorted(path.parent.name for path in self.root.glob(f"runs/*/{MANIFEST_FILE}"))

    def save(self, run: Run, *, overwrite: bool = False) -> Path:
        """Write a run to a temporary folder, then move it into place.

        If anything fails, a run that already existed under this name is left as it was.
        """
        target = self.path(run.manifest.run)
        if target.exists() and not overwrite:
            raise RunExistsError(f"run {run.manifest.run!r} already exists in {self.root}")
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary_root = self.root / "tmp"
        temporary_root.mkdir(exist_ok=True)
        workspace = Path(tempfile.mkdtemp(dir=temporary_root))
        try:
            new = workspace / "new"
            new.mkdir()
            _write_calls(new / CALLS_FILE, run.calls)
            _write_manifest(new / MANIFEST_FILE, run.manifest)
            _replace_folder(new, target, backup=workspace / "old")
        finally:
            shutil.rmtree(workspace, ignore_errors=True)
            if not any(temporary_root.iterdir()):
                temporary_root.rmdir()
        return target

    def load(self, name: str) -> Run:
        """Read a run and check every hash. Raises ``IntegrityError`` if anything was changed."""
        folder = self.path(name)
        if not (folder / MANIFEST_FILE).is_file():
            known = ", ".join(self.names()) or "none"
            raise RunNotFoundError(f"no run named {name!r} in {self.root} (available: {known})")
        try:
            run = Run(
                manifest=_read_manifest(folder / MANIFEST_FILE),
                calls=_read_calls(folder / CALLS_FILE),
            )
        except (ValidationError, json.JSONDecodeError, UnicodeDecodeError, OSError) as error:
            raise IntegrityError(f"run {name!r} has an unreadable file: {error}") from error
        verify(run)
        return run


def verify(run: Run) -> None:
    """Check that the calls are complete, in order and unchanged since they were recorded."""
    name = run.manifest.run
    for position, call in enumerate(run.calls):
        if call.seq != position:
            raise IntegrityError(f"run {name!r}: expected call #{position}, found #{call.seq}")
        if call.request_hash != request_hash(call.name, call.request):
            raise IntegrityError(f"run {name!r}: the request of call #{position} was changed")
        if call.outcome_hash != outcome_hash(call.outcome):
            raise IntegrityError(f"run {name!r}: the outcome of call #{position} was changed")
    if len(run.calls) != run.manifest.call_count or run_hash(run.calls) != (
        run.manifest.content_hash
    ):
        raise IntegrityError(f"run {name!r}: {CALLS_FILE} does not match {MANIFEST_FILE}")


def _write_calls(path: Path, calls: list[CallRecord]) -> None:
    with path.open("w", encoding="utf-8", newline="\n") as file:
        for call in calls:
            file.write(to_json(call.model_dump(mode="json")) + "\n")


def _write_manifest(path: Path, manifest: RunManifest) -> None:
    text = json.dumps(manifest.model_dump(mode="json"), ensure_ascii=False, indent=2)
    path.write_text(text + "\n", encoding="utf-8", newline="\n")


def _read_calls(path: Path) -> list[CallRecord]:
    """Parse one call per line.

    ``str.splitlines`` is avoided because it also splits on rare characters such as U+2028,
    which are legal inside JSON text.
    """
    lines = path.read_text(encoding="utf-8").split("\n")
    return [CallRecord.model_validate(json.loads(line)) for line in lines if line.strip()]


def _read_manifest(path: Path) -> RunManifest:
    """Parse the manifest, checking the version first so that old tools fail clearly."""
    data = json.loads(path.read_text(encoding="utf-8"))
    version = data.get("schema_version") if isinstance(data, dict) else None
    if version != SCHEMA_VERSION:
        raise ReplaydeckError(
            f"{path} uses schema version {version!r}; this replaydeck reads {SCHEMA_VERSION}"
        )
    return RunManifest.model_validate(data)


def _replace_folder(new: Path, target: Path, *, backup: Path) -> None:
    """Move ``new`` to ``target``, putting the previous folder back if the move fails."""
    had_previous = target.exists()
    if had_previous:
        target.rename(backup)
    try:
        new.rename(target)
    except OSError:
        if had_previous:
            backup.rename(target)
        raise
