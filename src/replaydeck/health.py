"""Check the runs in a store: can they be read, and do they contain anything secret?"""

import platform
import shutil
import subprocess
from collections.abc import Iterator
from importlib import metadata
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from replaydeck import __version__
from replaydeck.errors import ReplaydeckError
from replaydeck.record import with_environment_secrets
from replaydeck.store import RunStore

_LIBRARIES = ("httpx", "httpx2", "openai", "anthropic", "ollama", "mcp", "pytest")


class Finding(BaseModel):
    """Text in a run that today's rules would remove. The text itself is never shown."""

    run: str
    where: str
    rule: str
    count: int


def find_secrets(store: RunStore, names: list[str]) -> list[Finding]:
    """Apply the current rules, and the secrets in the environment, to runs that already exist."""
    findings: list[Finding] = []
    for name in names:
        run = store.load(name)
        parts = [("manifest", run.manifest.model_dump())]
        parts += [(f"call #{call.seq}", call.model_dump()) for call in run.calls + run.after_gap]
        for where, content in parts:
            redactor = with_environment_secrets(None)
            redactor.value(content)
            findings += [
                Finding(run=name, where=where, rule=rule, count=count)
                for rule, count in sorted(redactor.counts.items())
            ]
    return findings


class Check(BaseModel):
    """One line of ``replaydeck doctor``."""

    level: Literal["ok", "note", "problem"]
    text: str


def examine(root: Path) -> Iterator[Check]:
    """Look at the installation and at every run."""
    python = platform.python_version()
    yield Check(level="ok", text=f"replaydeck {__version__} on Python {python}")
    versions = [f"{name} {version}" for name in _LIBRARIES if (version := _version(name))]
    yield Check(level="ok", text=f"libraries: {', '.join(versions)}")
    store = RunStore(root)
    names = store.names()
    if not names:
        yield Check(level="note", text=f"no runs in {root} yet")
        return
    readable: list[str] = []
    for name in names:
        try:
            run = store.load(name)
        except ReplaydeckError as error:
            yield Check(level="problem", text=str(error))
            continue
        readable.append(name)
        if run.partial:
            count = len(run.calls)
            yield Check(level="note", text=f"run {name!r} is partial ({count} call(s) kept)")
    yield Check(level="ok", text=f"{len(readable)} of {len(names)} run(s) pass their checks")
    leaking = sorted({finding.run for finding in find_secrets(store, readable)})
    if leaking:
        hint = f"possible secrets in {', '.join(leaking)}; see `replaydeck redact-check`"
        yield Check(level="problem", text=hint)
    if _ignored_by_git(root):
        yield Check(level="note", text=f"git ignores {root}, so runs will not be committed")


def _version(name: str) -> str | None:
    try:
        return metadata.version(name)
    except metadata.PackageNotFoundError:
        return None


def _ignored_by_git(root: Path) -> bool:
    if not shutil.which("git"):
        return False
    command = ["git", "check-ignore", "-q", str(root / "runs" / "example")]
    return subprocess.run(command, capture_output=True, check=False).returncode == 0  # noqa: S603
