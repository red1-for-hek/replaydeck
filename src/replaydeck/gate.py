"""Compare runs against a budget and report the result for people, CI and code scanning.

See ADR-003. Everything is calculated from recorded files; nothing is run.
"""

import tomllib
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from replaydeck import __version__
from replaydeck.diff import INFORMATIONAL, Category, RunDiff, StepDiff, diff_runs, render_text
from replaydeck.errors import ReplaydeckError
from replaydeck.githistory import load_at, names_at
from replaydeck.pricing import PriceList
from replaydeck.schema import Run
from replaydeck.store import CALLS_FILE, RunStore

BUDGET_FILE = "budget.toml"
Counted = Literal["origin", "inherited", "unmatched", "truncated"]
_COUNTED: tuple[Counted, ...] = ("origin", "inherited", "unmatched", "truncated")


class Limits(BaseModel):
    """What may change. ``None`` means that there is no limit."""

    model_config = ConfigDict(extra="forbid")

    max_origin: int | None = Field(default=0, ge=0)
    max_inherited: int | None = Field(default=0, ge=0)
    max_unmatched: int | None = Field(default=0, ge=0)
    max_truncated: int | None = Field(default=0, ge=0)
    max_token_increase_percent: float | None = Field(default=None, ge=0)
    max_cost_increase_percent: float | None = Field(default=None, ge=0)
    ignore: list[Category] = Field(default_factory=list)


class Budget(BaseModel):
    """A budget file: limits for all runs and different limits for named ones."""

    model_config = ConfigDict(extra="forbid")

    default: Limits = Field(default_factory=Limits)
    runs: dict[str, dict[str, Any]] = Field(default_factory=dict)

    def limits_for(self, name: str) -> Limits:
        """A named run changes only the limits it mentions."""
        return Limits.model_validate(self.default.model_dump() | self.runs.get(name, {}))


class Comparison(BaseModel):
    """One pair of runs. ``problems`` is empty when the pair is within its budget."""

    run: str
    counts: dict[Counted, int]
    problems: list[str]
    diff: RunDiff


class GateReport(BaseModel):
    """The result for all pairs."""

    report_version: Literal[1] = 1
    passed: bool
    comparisons: list[Comparison]
    unchanged: list[str] = Field(default_factory=list)
    added: list[str] = Field(default_factory=list)
    deleted: list[str] = Field(default_factory=list)


def load_budget(path: Path) -> Budget:
    """Read a budget file and check every limit in it before it is used."""
    try:
        budget = Budget.model_validate(tomllib.loads(path.read_text("utf-8")))
        for name in budget.runs:
            budget.limits_for(name)
    except (OSError, tomllib.TOMLDecodeError, UnicodeDecodeError, ValidationError) as error:
        raise ReplaydeckError(f"cannot read the budget from {path}: {error}") from error
    return budget


def compare(name: str, a: Run, b: Run, budget: Budget, prices: PriceList | None) -> Comparison:
    """Compare two runs and list every limit that is exceeded."""
    limits = budget.limits_for(name)
    diff = diff_runs(a, b, prices)
    counts: dict[Counted, int] = dict.fromkeys(_COUNTED, 0)
    for step in diff.steps:
        if step.cause and not _ignored(step, limits):
            counts[step.cause] += 1
    problems = [
        f"{counts[cause]} {cause} step(s), {limit} allowed"
        for cause in _COUNTED
        if (limit := getattr(limits, f"max_{cause}")) is not None and counts[cause] > limit
    ]
    if b.partial and not counts["truncated"] and limits.max_truncated is not None:
        problems.append("the new recording is partial")
    problems += _token_problems(diff, limits) + _cost_problems(diff, limits)
    return Comparison(run=name, counts=counts, problems=problems, diff=diff)


def gate_pair(a: Run, b: Run, budget: Budget, prices: PriceList | None = None) -> GateReport:
    """Check one candidate run against one baseline run."""
    comparison = compare(b.manifest.run, a, b, budget, prices)
    return GateReport(passed=not comparison.problems, comparisons=[comparison])


def gate_against(
    ref: str, root: Path, budget: Budget, prices: PriceList | None = None
) -> GateReport:
    """Check every run in the store against its version in another commit."""
    store = RunStore(root)
    before, now = set(names_at(ref, root)), set(store.names())
    comparisons: list[Comparison] = []
    unchanged: list[str] = []
    for name in sorted(before & now):
        old, new = load_at(ref, name, root), store.load(name)
        if old.manifest.content_hash == new.manifest.content_hash and old.partial == new.partial:
            unchanged.append(name)
        else:
            comparisons.append(compare(name, old, new, budget, prices))
    deleted = sorted(before - now)
    return GateReport(
        passed=not deleted and not any(comparison.problems for comparison in comparisons),
        comparisons=comparisons,
        unchanged=unchanged,
        added=sorted(now - before),
        deleted=deleted,
    )


def _ignored(step: StepDiff, limits: Limits) -> bool:
    """A step is ignored when everything that changed in it is on the ignore list."""
    changed = {change.category for change in step.changes} - INFORMATIONAL
    return bool(changed) and changed <= set(limits.ignore)


def _token_problems(diff: RunDiff, limits: Limits) -> list[str]:
    limit = limits.max_token_increase_percent
    if limit is None:
        return []
    before, after = (
        None
        if side.usage.input_tokens is None or side.usage.output_tokens is None
        else side.usage.input_tokens + side.usage.output_tokens
        for side in (diff.a, diff.b)
    )
    return _increase_problems("tokens", before, after, limit)


def _cost_problems(diff: RunDiff, limits: Limits) -> list[str]:
    limit = limits.max_cost_increase_percent
    if limit is None:
        return []
    before, after = (side.cost.amount if side.cost else None for side in (diff.a, diff.b))
    return _increase_problems("estimated cost", before, after, limit)


def _increase_problems(
    what: str, before: float | None, after: float | None, limit: float
) -> list[str]:
    """A limit that cannot be checked is a problem too, or it would seem to have been met."""
    if before is None or after is None:
        return [f"{what} has a limit but is not known for both runs"]
    if after <= before * (1 + limit / 100):
        return []
    grown = f"{(after - before) / before * 100:.1f}%" if before else "from zero"
    return [f"{what} grew {grown}, {limit:g}% allowed"]


def render_gate(report: GateReport) -> str:
    """Format the result for a terminal."""
    lines = []
    for comparison in report.comparisons:
        lines += [f"{'FAIL' if comparison.problems else 'ok  '} {comparison.run}"]
        lines += [f"       {problem}" for problem in comparison.problems]
        if comparison.problems:
            lines += [
                "",
                *(f"  {line}".rstrip() for line in render_text(comparison.diff).split("\n")),
                "",
            ]
    lines += [f"FAIL {name}\n       the run was deleted" for name in report.deleted]
    lines += [f"ok   {name} (unchanged)" for name in report.unchanged]
    lines += [f"new  {name} (nothing to compare with)" for name in report.added]
    lines.append(f"Drift budget: {'passed' if report.passed else 'EXCEEDED'}")
    return "\n".join(lines)


def render_markdown(report: GateReport) -> str:
    """Format the result for a pull request.

    Recorded text comes from models and tools, so it is only shown inside code blocks.
    """
    lines = [f"## replaydeck: drift budget {'passed' if report.passed else 'exceeded'}", ""]
    if report.comparisons or report.deleted:
        lines += [
            "| Run | Origin | Inherited | Unmatched | Truncated | Result |",
            "|---|---|---|---|---|---|",
        ]
    for comparison in report.comparisons:
        counts = " | ".join(str(comparison.counts[cause]) for cause in _COUNTED)
        result = "; ".join(comparison.problems) or "within budget"
        lines.append(f"| `{comparison.run}` | {counts} | {result} |")
    lines += [f"| `{name}` | - | - | - | - | deleted |" for name in report.deleted]
    for title, names in (("Unchanged", report.unchanged), ("New", report.added)):
        if names:
            lines += ["", f"{title}: {', '.join(f'`{name}`' for name in names)}"]
    for comparison in report.comparisons:
        text = render_text(comparison.diff)
        fence = "`" * (max((len(run) for run in _backtick_runs(text)), default=0) + 3)
        lines += ["", f"<details><summary>{comparison.run}</summary>", ""]
        lines += [f"{fence}text", text, fence, "", "</details>"]
    return "\n".join([*lines, ""])


def _backtick_runs(text: str) -> list[str]:
    return ["`" * len(part) for part in "".join(c if c == "`" else " " for c in text).split()]


_SARIF_RULES: dict[Counted | Literal["budget", "deleted"], str] = {
    "origin": "Same input, different output",
    "inherited": "The input of this call changed",
    "unmatched": "Only one of the runs made this call",
    "truncated": "The other recording stopped before this call",
    "budget": "Tokens or estimated cost grew too much",
    "deleted": "A recorded run was deleted",
}


def to_sarif(report: GateReport, root: Path) -> dict[str, Any]:
    """Build a SARIF 2.1.0 log, the format GitHub code scanning reads."""
    results: list[dict[str, Any]] = []
    for comparison in report.comparisons:
        level = "error" if comparison.problems else "note"
        for index, step in enumerate(comparison.diff.steps):
            if step.cause:
                changes = "; ".join(
                    f"{change.category} {change.path}".rstrip() + f": {change.a} -> {change.b}"
                    for change in step.changes
                    if change.category not in INFORMATIONAL
                )
                what = "model call" if step.kind == "llm" else f"tool {step.name}"
                text = f"{comparison.run}, step {index}, {what}: {changes}"
                line = _nearest_line(comparison.diff.steps, index)
                results.append(_sarif_result(step.cause, level, text, root, comparison.run, line))
        for problem in comparison.problems:
            if "step(s)" not in problem:
                text = f"{comparison.run}: {problem}"
                results.append(_sarif_result("budget", level, text, root, comparison.run, 1))
    for name in report.deleted:
        text = f"The run {name} was deleted"
        results.append(_sarif_result("deleted", "error", text, root, name, 1))
    return {
        "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
        "version": "2.1.0",
        "runs": [
            {
                "tool": {
                    "driver": {
                        "name": "replaydeck",
                        "version": __version__,
                        "informationUri": "https://github.com/red1-for-hek/replaydeck",
                        "rules": [
                            {"id": f"replaydeck/{rule}", "shortDescription": {"text": text}}
                            for rule, text in _SARIF_RULES.items()
                        ],
                    }
                },
                "results": results,
            }
        ],
    }


def _nearest_line(steps: list[StepDiff], index: int) -> int:
    """The line of the new file for a step, or of the last call before it if it has none."""
    before = (step.seq_b for step in reversed(steps[: index + 1]) if step.seq_b is not None)
    return next(before, 0) + 1


def _sarif_result(
    rule: str, level: str, text: str, root: Path, run: str, line: int
) -> dict[str, Any]:
    return {
        "ruleId": f"replaydeck/{rule}",
        "level": level,
        "message": {"text": text},
        "locations": [
            {
                "physicalLocation": {
                    "artifactLocation": {"uri": (root / "runs" / run / CALLS_FILE).as_posix()},
                    "region": {"startLine": line},
                }
            }
        ],
    }
