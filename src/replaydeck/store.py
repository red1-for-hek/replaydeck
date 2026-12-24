"""Read and write runs as plain files. See docs/adr/ADR-001-run-format.md."""

import json
import os
import re
import shutil
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from itertools import pairwise
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from replaydeck.errors import IntegrityError, ReplaydeckError, RunExistsError, RunNotFoundError
from replaydeck.hashing import outcome_hash, request_hash, run_hash, to_json
from replaydeck.schema import (
    READABLE_VERSIONS,
    CallRecord,
    Run,
    RunManifest,
    RunStatus,
    total_usage,
)

DEFAULT_ROOT = Path(".replaydeck")
CALLS_FILE = "calls.jsonl"
MANIFEST_FILE = "manifest.json"
PARTIAL_SUFFIX = ".partial"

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
        """Names of all runs, including partial ones, sorted."""
        return sorted(path.parent.name for path in self.root.glob(f"runs/*/{MANIFEST_FILE}"))

    def status(self, name: str) -> RunStatus:
        """Whether recording ended normally, without checking the whole run."""
        try:
            data = json.loads((self.path(name) / MANIFEST_FILE).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return "complete"  # unreadable, so treat it as something that must not be replaced
        is_partial = isinstance(data, dict) and data.get("status") == "partial"
        return "partial" if is_partial else "complete"

    def save(self, run: Run, *, overwrite: bool = False) -> Path:
        """Write a run to a temporary folder, then move it into place.

        If anything fails, a run that already existed under this name is left as it was.
        """
        target = self.path(run.manifest.run)
        if target.exists() and not overwrite:
            raise RunExistsError(f"run {run.manifest.run!r} already exists in {self.root}")
        target.parent.mkdir(parents=True, exist_ok=True)
        with self._workspace() as workspace:
            new = workspace / "new"
            new.mkdir()
            _write_calls(new / CALLS_FILE, run.calls)
            _write_manifest(new / MANIFEST_FILE, run.manifest)
            _replace_folder(new, target, backup=workspace / "old")
        return target

    def adopt(self, folder: Path, name: str) -> None:
        """Copy a run's folder into the store unchanged, replacing a run with the same name."""
        target = self.path(name)
        target.parent.mkdir(parents=True, exist_ok=True)
        with self._workspace() as workspace:
            shutil.copytree(folder, workspace / "new")
            _replace_folder(workspace / "new", target, backup=workspace / "old")

    def load(self, name: str) -> Run:
        """Read a run and check every hash. Raises ``IntegrityError`` if anything was changed."""
        folder = self.path(name)
        if not (folder / MANIFEST_FILE).is_file():
            known = ", ".join(self.names()) or "none"
            raise RunNotFoundError(f"no run named {name!r} in {self.root} (available: {known})")
        try:
            manifest = _read_manifest(folder / MANIFEST_FILE)
            calls = _read_calls(folder / CALLS_FILE, allow_torn_end=manifest.status == "partial")
        except (ValidationError, json.JSONDecodeError, UnicodeDecodeError, OSError) as error:
            raise IntegrityError(f"run {name!r} has an unreadable file: {error}") from error
        if manifest.status == "partial":
            return _load_partial(manifest, calls)
        run = Run(manifest=manifest, calls=calls)
        verify(run)
        return run

    @contextmanager
    def _workspace(self) -> Iterator[Path]:
        """A temporary folder inside the store, so that moving out of it is a simple rename."""
        temporary_root = self.root / "tmp"
        temporary_root.mkdir(parents=True, exist_ok=True)
        workspace = Path(tempfile.mkdtemp(dir=temporary_root))
        try:
            yield workspace
        finally:
            shutil.rmtree(workspace, ignore_errors=True)
            with suppress(OSError):  # another process may still be using the folder
                temporary_root.rmdir()


class RunWriter:
    """Writes a run while it is being recorded, so that a crash leaves every finished call.

    See "Crash safety / partial tapes" in ADR-002. A complete run with the same name is only
    replaced at the very end.
    """

    def __init__(self, store: RunStore, manifest: RunManifest, *, overwrite: bool = False) -> None:
        self._store = store
        self._target = store.path(manifest.run)
        self.name = manifest.run
        if store.exists(self.name):
            if not overwrite:
                partial = "a partial run" if store.status(self.name) == "partial" else "run"
                raise RunExistsError(
                    f"{partial} {self.name!r} already exists in {store.root}; "
                    "choose another name or allow overwriting"
                )
            if store.status(self.name) == "complete":
                self.name += PARTIAL_SUFFIX
                if store.exists(self.name) and store.status(self.name) == "complete":
                    raise RunExistsError(f"run {self.name!r} is in the way; rename or delete it")
        self.folder = store.path(self.name)
        if self.folder.exists():
            shutil.rmtree(self.folder)
        self.folder.mkdir(parents=True)
        self._manifest = manifest.model_copy(update={"run": self.name})
        self._write_manifest()
        self._file = (self.folder / CALLS_FILE).open("a", encoding="utf-8", newline="\n")

    def append(self, call: CallRecord) -> None:
        """Add one finished call and hand it to the operating system before returning."""
        self._file.write(_call_line(call))
        self._file.flush()
        count = self._manifest.call_count + 1
        self._manifest = self._manifest.model_copy(update={"call_count": count})
        # The count may lag behind the file. On Windows another program that is reading the
        # manifest can block the update for a moment, which is no reason to stop recording.
        with suppress(PermissionError):
            self._write_manifest()

    def rewrite(self, calls: list[CallRecord], metadata: dict[str, str]) -> None:
        """Replace what has been written so far, after learning that it contains a secret."""
        self._file.close()
        self._replace_calls(calls)
        self._file = (self.folder / CALLS_FILE).open("a", encoding="utf-8", newline="\n")
        self._manifest = self._manifest.model_copy(update={"metadata": metadata})
        self._write_manifest()

    def finish(self, run: Run) -> None:
        """Write the final calls and manifest. A complete run moves to its own name."""
        self._file.close()
        self._replace_calls(run.calls)
        name = self.name if run.partial else self._target.name
        self._manifest = run.manifest.model_copy(update={"run": name})
        self._write_manifest()
        if not run.partial and self.folder != self._target:
            with self._store._workspace() as workspace:
                _replace_folder(self.folder, self._target, backup=workspace / "old")

    def close(self) -> None:
        """Stop writing and leave the files as they are."""
        self._file.close()

    def _replace_calls(self, calls: list[CallRecord]) -> None:
        temporary = self.folder / f"{CALLS_FILE}.tmp"
        _write_calls(temporary, calls)
        os.replace(temporary, self.folder / CALLS_FILE)

    def _write_manifest(self) -> None:
        temporary = self.folder / f"{MANIFEST_FILE}.tmp"
        _write_manifest(temporary, self._manifest)
        os.replace(temporary, self.folder / MANIFEST_FILE)


def with_totals(manifest: RunManifest, calls: list[CallRecord]) -> RunManifest:
    """Fill in everything in a manifest that is calculated from the calls."""
    summaries = [call.summary for call in calls if call.summary]
    return manifest.model_copy(
        update={
            "models": sorted({summary.model for summary in summaries if summary.model}),
            "call_count": len(calls),
            "usage": total_usage([summary.usage for summary in summaries]),
            "content_hash": run_hash(calls),
        }
    )


def _load_partial(manifest: RunManifest, calls: list[CallRecord]) -> Run:
    """Check a partial run and separate the calls before the first gap from the rest."""
    name = manifest.run
    calls = sorted(calls, key=lambda call: call.seq)
    for call, following in pairwise(calls):
        if call.seq == following.seq:
            raise IntegrityError(f"run {name!r}: call #{call.seq} appears twice")
    for call in calls:
        _verify_call(name, call)
    if len(calls) < manifest.call_count:
        raise IntegrityError(
            f"run {name!r}: {manifest.call_count} call(s) were completed, but only {len(calls)} "
            f"are in {CALLS_FILE}"
        )
    if manifest.content_hash and manifest.content_hash != run_hash(calls):
        raise IntegrityError(f"run {name!r}: {CALLS_FILE} does not match {MANIFEST_FILE}")
    before_gap = [call for position, call in enumerate(calls) if call.seq == position]
    return Run(
        manifest=with_totals(manifest, before_gap),
        calls=before_gap,
        after_gap=calls[len(before_gap) :],
    )


def verify(run: Run) -> None:
    """Check that the calls are complete, in order and unchanged since they were recorded."""
    name = run.manifest.run
    for position, call in enumerate(run.calls):
        if call.seq != position:
            raise IntegrityError(f"run {name!r}: expected call #{position}, found #{call.seq}")
        _verify_call(name, call)
    if len(run.calls) != run.manifest.call_count or run_hash(run.calls) != (
        run.manifest.content_hash
    ):
        raise IntegrityError(f"run {name!r}: {CALLS_FILE} does not match {MANIFEST_FILE}")


def _verify_call(name: str, call: CallRecord) -> None:
    if call.request_hash != request_hash(call.name, call.request):
        raise IntegrityError(f"run {name!r}: the request of call #{call.seq} was changed")
    if call.outcome_hash != outcome_hash(call.outcome):
        raise IntegrityError(f"run {name!r}: the outcome of call #{call.seq} was changed")


def _call_line(call: CallRecord) -> str:
    return to_json(call.model_dump()) + "\n"


def _write_calls(path: Path, calls: list[CallRecord]) -> None:
    with path.open("w", encoding="utf-8", newline="\n") as file:
        for call in calls:
            file.write(_call_line(call))


def _write_manifest(path: Path, manifest: RunManifest) -> None:
    text = json.dumps(manifest.model_dump(), ensure_ascii=False, indent=2)
    path.write_text(text + "\n", encoding="utf-8", newline="\n")


def _read_calls(path: Path, *, allow_torn_end: bool = False) -> list[CallRecord]:
    """Parse one call per line.

    Lines are split on the newline byte only, because other characters that Python treats as line
    breaks, such as U+2028, are legal inside JSON text. With ``allow_torn_end`` an unreadable last
    line is ignored if it has no newline, which is what a crash in the middle of a write leaves.
    """
    *lines, end = path.read_bytes().split(b"\n")
    calls = [CallRecord.model_validate(_parse_line(line)) for line in lines if line.strip()]
    if end.strip():
        try:
            last = _parse_line(end)
        except ValueError:
            if not allow_torn_end:
                raise
        else:
            calls.append(CallRecord.model_validate(last))
    return calls


def _parse_line(line: bytes) -> Any:
    return json.loads(line.decode("utf-8"))


def _read_manifest(path: Path) -> RunManifest:
    """Parse the manifest, checking the version first so that old tools fail clearly."""
    data = json.loads(path.read_text(encoding="utf-8"))
    version = data.get("schema_version") if isinstance(data, dict) else None
    if version not in READABLE_VERSIONS:
        readable = " and ".join(str(number) for number in READABLE_VERSIONS)
        raise ReplaydeckError(
            f"{path} uses schema version {version!r}; this replaydeck reads versions {readable}"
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
