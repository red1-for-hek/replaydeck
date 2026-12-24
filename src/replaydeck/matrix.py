"""Record one program with several models, more than once, and compare what they did.

Each recording runs in its own process, so nothing carries over from one to the next.
"""

import os
import re
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from replaydeck.diff import diff_runs
from replaydeck.errors import ReplaydeckError
from replaydeck.jsondiff import printable
from replaydeck.pricing import Cost, PriceList, estimate_cost, format_cost
from replaydeck.schema import Run
from replaydeck.store import RunStore, check_run_name

MODEL_VARIABLE = "REPLAYDECK_MODEL"
_PLACEHOLDER = "{model}"


class Cell(BaseModel):
    """One recording. ``first_change`` is the step at which it left the baseline."""

    run: str
    model: str
    status: Literal["complete", "partial", "missing"]
    answered_by: list[str]
    tool_path: list[str]
    input_tokens: int | None
    output_tokens: int | None
    cost: Cost | None
    diverged: bool | None
    first_change: int | None


class MatrixReport(BaseModel):
    """All recordings, and how many different tool paths each model took."""

    report_version: Literal[1] = 1
    baseline: str | None
    cells: list[Cell]
    tool_paths: dict[str, int]
    complete: bool


def plan(name: str, models: Sequence[str], repeat: int) -> dict[str, str]:
    """Give every recording a name and return the model for each of them."""
    if repeat < 1:
        raise ReplaydeckError("--repeat must be at least 1")
    runs: dict[str, str] = {}
    for model in dict.fromkeys(models):
        slug = re.sub(r"[^a-z0-9._-]+", "-", model.lower()).strip("-.") or "model"
        for number in range(1, repeat + 1):
            run = check_run_name(f"{name}.{slug}.{number}")
            if run in runs:
                raise ReplaydeckError(f"{model!r} and {runs[run]!r} give the same run name")
            runs[run] = model
    return runs


def record_all(
    runs: dict[str, str],
    program: Sequence[str],
    root: Path,
    *,
    source: str | None = None,
    at: int = 0,
    overwrite: bool = False,
    live_tools: bool = False,
) -> None:
    """Record every run in turn. A program that fails leaves a partial run and does not stop us."""
    store = RunStore(root)
    taken = [run for run in runs if store.exists(run)]
    if taken and not overwrite:
        raise ReplaydeckError(f"these runs already exist: {', '.join(taken)}")
    for run, model in runs.items():
        options = ["--root", str(root), "--meta", f"model={model}"]
        options += ["--overwrite"] if overwrite else []
        if source is None:
            command = ["record", *options, run]
        else:
            options += ["--at", str(at), *(["--live-tools"] if live_tools else [])]
            command = ["fork", *options, source, run]
        filled = [part.replace(_PLACEHOLDER, model) for part in program]
        subprocess.run(  # noqa: S603 - this runs the program the user asked for
            [sys.executable, "-m", "replaydeck", *command, *filled],
            env={**os.environ, MODEL_VARIABLE: model},
            check=False,
        )


def report(
    runs: dict[str, str], root: Path, *, source: str | None = None, prices: PriceList | None = None
) -> MatrixReport:
    """Compare every run with the source, or else with the first complete run."""
    store = RunStore(root)
    loaded = {run: store.load(run) if store.exists(run) else None for run in runs}
    complete = [run for run in loaded.values() if run and not run.partial]
    baseline = store.load(source) if source else next(iter(complete), None)
    cells = [_cell(name, model, loaded[name], baseline, prices) for name, model in runs.items()]
    paths = {
        model: len(
            {tuple(c.tool_path) for c in cells if c.model == model and c.status == "complete"}
        )
        for model in dict.fromkeys(runs.values())
    }
    return MatrixReport(
        baseline=baseline.manifest.run if baseline else None,
        cells=cells,
        tool_paths=paths,
        complete=len(complete) == len(runs),
    )


def _cell(
    name: str, model: str, run: Run | None, baseline: Run | None, prices: PriceList | None
) -> Cell:
    if run is None:
        return Cell(
            run=name,
            model=model,
            status="missing",
            answered_by=[],
            tool_path=[],
            input_tokens=None,
            output_tokens=None,
            cost=None,
            diverged=None,
            first_change=None,
        )
    is_baseline = baseline is not None and baseline.manifest.run == name
    diff = diff_runs(baseline, run) if baseline and not is_baseline else None
    changed = (
        (index for index, step in enumerate(diff.steps) if step.cause not in (None, "truncated"))
        if diff
        else iter(())
    )
    return Cell(
        run=name,
        model=model,
        status=run.manifest.status,
        answered_by=run.manifest.models,
        tool_path=[call.name for call in run.calls if call.kind == "tool"],
        input_tokens=run.manifest.usage.input_tokens,
        output_tokens=run.manifest.usage.output_tokens,
        cost=estimate_cost(run, prices) if prices else None,
        diverged=diff.diverged if diff else None,
        first_change=next(changed, None),
    )


def render_matrix(report: MatrixReport) -> str:
    """Format the report for a terminal."""
    lines = [f"Baseline: {report.baseline or 'none'}", ""]
    for cell in report.cells:
        path = " > ".join(printable(name)[1:-1] for name in cell.tool_path) or "no tools"
        if cell.status == "missing":
            verdict = "NOT RECORDED"
        elif cell.run == report.baseline:
            verdict = "baseline"
        elif cell.first_change is not None:
            verdict = f"diverged at step {cell.first_change}"
        else:
            same = "same behavior" if cell.status == "complete" else "no change before it stopped"
            verdict = "not compared" if cell.diverged is None else same
        lines.append(f"{cell.run}: {verdict}{' (PARTIAL)' if cell.status == 'partial' else ''}")
        cost = f", {format_cost(cell.cost)} (estimate)" if cell.cost else ""
        lines.append(f"    tokens {cell.input_tokens} in / {cell.output_tokens} out{cost}")
        lines.append(f"    tools  {path}")
    lines.append("")
    for model, count in report.tool_paths.items():
        total = sum(cell.model == model and cell.status == "complete" for cell in report.cells)
        lines.append(f"{printable(model)[1:-1]}: {count} different tool path(s) in {total} run(s)")
    lines.append("Different runs of one model can differ by chance. Repeat before you conclude.")
    return "\n".join(lines)
