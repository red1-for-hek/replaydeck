"""Move runs between projects as one ``.tape`` file. See ADR-003."""

import re
import shutil
import tempfile
import zipfile
from pathlib import Path

from replaydeck.errors import IntegrityError, ReplaydeckError, RunExistsError
from replaydeck.store import CALLS_FILE, MANIFEST_FILE, RunStore

_MEMBER = re.compile(rf"runs/([^/\\]+)/({re.escape(CALLS_FILE)}|{re.escape(MANIFEST_FILE)})")
# A ZIP file can be tiny and still unpack to an enormous size.
MAX_UNPACKED_BYTES = 512 * 1024 * 1024
_FIXED_TIME = (1980, 1, 1, 0, 0, 0)


def export_runs(store: RunStore, names: list[str], target: Path) -> None:
    """Write runs to a bundle after checking them. The same runs always give the same bytes."""
    if not names:
        raise ReplaydeckError("name at least one run to export")
    for name in names:
        store.load(name)
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        for name in sorted(set(names)):
            for file in (CALLS_FILE, MANIFEST_FILE):
                entry = zipfile.ZipInfo(f"runs/{name}/{file}", _FIXED_TIME)
                entry.compress_type = zipfile.ZIP_DEFLATED
                entry.create_system = 3  # otherwise the bytes would depend on the system
                content = (store.path(name) / file).read_bytes().replace(b"\r\n", b"\n")
                archive.writestr(entry, content)


def import_runs(store: RunStore, source: Path, *, overwrite: bool = False) -> list[str]:
    """Check every run in a bundle and only then add them to the store."""
    with tempfile.TemporaryDirectory() as folder:
        incoming = RunStore(folder)
        try:
            with zipfile.ZipFile(source) as archive:
                _unpack(archive, incoming)
        except (OSError, zipfile.BadZipFile) as error:
            raise ReplaydeckError(f"cannot read {source}: {error}") from error
        names = incoming.names()
        if not names:
            raise ReplaydeckError(f"{source} contains no runs")
        for name in names:
            incoming.load(name)
            if store.exists(name) and not overwrite:
                raise RunExistsError(f"run {name!r} already exists in {store.root}")
        for name in names:
            target = store.path(name)
            if target.exists():
                shutil.rmtree(target)
            shutil.copytree(incoming.path(name), target)
        return names


def _unpack(archive: zipfile.ZipFile, store: RunStore) -> None:
    """Copy only the expected files, so a prepared archive cannot write anywhere else."""
    remaining = MAX_UNPACKED_BYTES
    for entry in archive.infolist():
        match = _MEMBER.fullmatch(entry.filename)
        if match is None:
            raise IntegrityError(f"unexpected file in the bundle: {entry.filename!r}")
        folder = store.path(match[1])  # refuses unsafe names
        folder.mkdir(parents=True, exist_ok=True)
        with archive.open(entry) as packed:
            content = packed.read(remaining + 1)
        remaining -= len(content)
        if remaining < 0:
            raise IntegrityError("the bundle is too large when unpacked")
        (folder / match[2]).write_bytes(content)
