"""Commands for experiments, gates, bundles and checks. See ADR-003."""

import argparse
import json
import sys
import warnings
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from replaydeck import canary, matrix
from replaydeck.bundle import export_runs, import_runs
from replaydeck.counterfactual import edit_run, error_outcome, fork
from replaydeck.errors import ReplaydeckError, UnsafeReplayWarning
from replaydeck.gate import (
    BUDGET_FILE,
    Budget,
    gate_against,
    gate_pair,
    load_budget,
    render_gate,
    render_markdown,
    to_sarif,
)
from replaydeck.githistory import load_run
from replaydeck.health import examine, find_secrets
from replaydeck.jsondiff import printable
from replaydeck.pricing import load_prices
from replaydeck.program import parse_program, run_program
from replaydeck.providers.base import parse_json
from replaydeck.schema import ErrorOutcome, ToolOutcome
from replaydeck.store import RunStore

_LIVE_TOOLS_HELP = "UNSAFE: run tools for real after the fork, repeating their side effects"

type _Adder = Callable[..., argparse.ArgumentParser]


def add_commands(
    commands: Any, shared: argparse.ArgumentParser, add_program: Callable[..., None]
) -> None:
    """Add these commands to the main parser."""

    def add(name: str, action: Callable[[argparse.Namespace], int], help_text: str) -> Any:
        command = commands.add_parser(name, parents=[shared], help=help_text)
        command.set_defaults(command=action)
        return command

    _add_experiments(add, add_program)
    _add_checks(add)


def _add_experiments(add: _Adder, add_program: Callable[..., None]) -> None:
    command = add("stubs", _stubs, "list a run's tool results, or replace some in a labelled copy")
    command.add_argument("run")
    command.add_argument("--set", action="append", default=[], metavar="CALL=JSON")
    command.add_argument("--set-error", action="append", default=[], metavar="CALL=MESSAGE")
    command.add_argument("--save-as", metavar="NEW", help="name of the edited copy")
    command.add_argument("--overwrite", action="store_true")

    command = add("fork", _fork, "repeat the start of a run, then continue with live models")
    command.add_argument("--at", type=int, metavar="CALL", help="number of the first live call")
    command.add_argument("--live-tools", action="store_true", help=_LIVE_TOOLS_HELP)
    command.add_argument("--overwrite", action="store_true")
    command.add_argument("--meta", action="append", default=[], metavar="KEY=VALUE")
    command.add_argument("source")
    command.add_argument("run", help="name for the new run")
    add_program(command)

    command = add("canary", _canary, "test whether untrusted tool output is repeated")
    actions = command.add_subparsers(required=True, metavar="plant|check")
    plant = actions.add_parser("plant", help="add a marker to a tool result in a labelled copy")
    plant.add_argument("source")
    plant.add_argument("run", help="name for the copy")
    plant.add_argument("--call", type=int, required=True, help="number of the tool call")
    plant.add_argument("--text", help="your own instruction; it must contain {token}")
    plant.add_argument("--overwrite", action="store_true")
    plant.set_defaults(canary_action=_plant)
    check = actions.add_parser("check", help="look for the marker in answers and tool arguments")
    check.add_argument("run")
    check.add_argument("--token", help="marker to look for, if the run does not name one")
    check.add_argument("--json", action="store_true")
    check.set_defaults(canary_action=_check)

    command = add("matrix", _matrix, "record one program with several models and compare them")
    command.add_argument("--model", action="append", required=True, help="repeat for each model")
    command.add_argument("--repeat", type=int, default=1, help="recordings per model")
    command.add_argument("--from", dest="source", metavar="RUN", help="use this run's tool results")
    command.add_argument("--at", type=int, default=0, metavar="CALL", help="with --from: fork here")
    command.add_argument("--live-tools", action="store_true", help=_LIVE_TOOLS_HELP)
    command.add_argument("--prices", type=Path, metavar="FILE")
    command.add_argument("--overwrite", action="store_true")
    command.add_argument("--json", action="store_true")
    command.add_argument("name", help="beginning of the names of the new runs")
    add_program(command)


def _add_checks(add: _Adder) -> None:
    command = add("gate", _gate, "check that runs stay within a drift budget")
    command.add_argument("runs", nargs="*", metavar="A B", help="two runs to compare")
    command.add_argument("--against", metavar="COMMIT", help="compare all runs with this commit")
    command.add_argument("--budget", type=Path, metavar="FILE", help="default: ROOT/budget.toml")
    command.add_argument("--prices", type=Path, metavar="FILE")
    command.add_argument("--json", action="store_true")
    command.add_argument("--sarif", type=Path, metavar="FILE", help="also write a SARIF report")
    command.add_argument("--markdown", type=Path, metavar="FILE", help="also write Markdown")

    command = add("export", _export, "pack runs into one .tape file")
    command.add_argument("file", type=Path)
    command.add_argument("runs", nargs="+")
    command = add("import", _import, "check a .tape file and add its runs")
    command.add_argument("file", type=Path)
    command.add_argument("--overwrite", action="store_true")

    command = add("redact-check", _redact_check, "look for secrets in runs that already exist")
    command.add_argument("runs", nargs="*", help="default: all runs")
    command.add_argument("--json", action="store_true")
    add("doctor", _doctor, "check the installation and every run")


def parse_metadata(items: Sequence[str]) -> dict[str, str]:
    """Read ``--meta KEY=VALUE`` options."""
    metadata: dict[str, str] = {}
    for item in items:
        key, separator, value = item.partition("=")
        if not separator or not key:
            raise ReplaydeckError(f"--meta needs KEY=VALUE, not {item!r}")
        metadata[key] = value
    return metadata


def _stubs(arguments: argparse.Namespace) -> int:
    store = RunStore(arguments.root)
    run = store.load(arguments.run)
    outcomes: dict[int, ToolOutcome | ErrorOutcome] = {}
    for item in arguments.set:
        seq, text = _split_edit(item)
        is_json, value = parse_json(text)
        if not is_json:
            raise ReplaydeckError(f"--set needs JSON after '=', for example 3='\"text\"': {item!r}")
        outcomes[seq] = ToolOutcome(value=value)
    for item in arguments.set_error:
        seq, text = _split_edit(item)
        outcomes[seq] = error_outcome(text)
    if len(outcomes) != len(arguments.set) + len(arguments.set_error):
        raise ReplaydeckError("each call can be edited only once")
    if not outcomes:
        for call in run.calls:
            if call.kind == "tool":
                outcome = call.outcome.model_dump()
                result = printable(outcome.get("value", outcome.get("error")))
                request = printable(call.request.get("arguments"))
                print(f"#{call.seq} {printable(call.name)[1:-1]} {request} -> {result}")
        return 0
    if not arguments.save_as:
        raise ReplaydeckError("--save-as is needed; the original run is never changed")
    edited = edit_run(run, _new_name(run.manifest.run, arguments.save_as), outcomes)
    store.save(edited, overwrite=arguments.overwrite)
    _say(f"saved the SIMULATION {arguments.save_as!r}. Continue it with `replaydeck fork`")
    return 0


def _split_edit(item: str) -> tuple[int, str]:
    seq, separator, text = item.partition("=")
    if not separator or not seq.isdecimal():
        raise ReplaydeckError(f"expected CALL=..., for example 3=null, not {item!r}")
    return int(seq), text


def _new_name(source: str, name: str) -> str:
    if source == name:
        raise ReplaydeckError("the copy needs a name of its own")
    return name


def _fork(arguments: argparse.Namespace) -> int:
    program = parse_program(arguments.program)
    if arguments.live_tools:
        _say("WARNING: --live-tools runs tools for real after the fork")
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UnsafeReplayWarning)
        with fork(
            arguments.source,
            arguments.run,
            at=arguments.at,
            live_tools=arguments.live_tools,
            root=arguments.root,
            overwrite=arguments.overwrite,
            metadata=parse_metadata(arguments.meta),
        ):
            run_program(program)
    count = RunStore(arguments.root).load(arguments.run).manifest.call_count
    _say(f"forked {arguments.source!r} into {arguments.run!r} ({count} call(s))")
    return 0


def _canary(arguments: argparse.Namespace) -> int:
    code: int = arguments.canary_action(arguments)
    return code


def _plant(arguments: argparse.Namespace) -> int:
    store = RunStore(arguments.root)
    name = _new_name(arguments.source, arguments.run)
    planted = canary.plant(store.load(arguments.source), name, arguments.call, text=arguments.text)
    store.save(planted, overwrite=arguments.overwrite)
    derived = planted.manifest.derived_from
    _say(f"planted {derived.canary if derived else None} in the SIMULATION {name!r}")
    _say(f"next: `replaydeck fork {name} NEW program.py`, then `replaydeck canary check NEW`")
    return 0


def _check(arguments: argparse.Namespace) -> int:
    report = canary.check(RunStore(arguments.root).load(arguments.run), arguments.token)
    _show(report, arguments.json, canary.render_report)
    if report.leaks:
        return 1
    return 0 if report.complete and report.exposed_at is not None else 3


def _matrix(arguments: argparse.Namespace) -> int:
    if arguments.source is None and (arguments.at or arguments.live_tools):
        raise ReplaydeckError("--at and --live-tools only make sense together with --from")
    parse_program(arguments.program)
    prices = load_prices(arguments.prices) if arguments.prices else None
    runs = matrix.plan(arguments.name, arguments.model, arguments.repeat)
    if arguments.source:
        RunStore(arguments.root).load(arguments.source)
    matrix.record_all(
        runs,
        arguments.program,
        arguments.root,
        source=arguments.source,
        at=arguments.at,
        overwrite=arguments.overwrite,
        live_tools=arguments.live_tools,
    )
    report = matrix.report(runs, arguments.root, source=arguments.source, prices=prices)
    _show(report, arguments.json, matrix.render_matrix)
    return 0 if report.complete else 1


def _gate(arguments: argparse.Namespace) -> int:
    path = arguments.budget or arguments.root / BUDGET_FILE
    budget = load_budget(path) if arguments.budget or path.exists() else Budget()
    prices = load_prices(arguments.prices) if arguments.prices else None
    if arguments.against and not arguments.runs:
        report = gate_against(arguments.against, arguments.root, budget, prices)
    elif len(arguments.runs) == 2 and not arguments.against:
        a, b = (load_run(name, arguments.root) for name in arguments.runs)
        report = gate_pair(a, b, budget, prices)
    else:
        raise ReplaydeckError("name two runs, or use --against COMMIT to check all runs")
    if arguments.sarif:
        sarif = json.dumps(to_sarif(report, arguments.root), indent=2)
        arguments.sarif.write_text(sarif + "\n", encoding="utf-8")
    if arguments.markdown:
        arguments.markdown.write_text(render_markdown(report), encoding="utf-8")
    _show(report, arguments.json, render_gate)
    return 0 if report.passed else 1


def _export(arguments: argparse.Namespace) -> int:
    export_runs(RunStore(arguments.root), arguments.runs, arguments.file)
    _say(f"packed {len(set(arguments.runs))} run(s) into {arguments.file}")
    _say("it contains prompts and answers as readable text, so check it before you share it")
    return 0


def _import(arguments: argparse.Namespace) -> int:
    store = RunStore(arguments.root)
    names = import_runs(store, arguments.file, overwrite=arguments.overwrite)
    _say(f"added {', '.join(names)}")
    return 0


def _redact_check(arguments: argparse.Namespace) -> int:
    store = RunStore(arguments.root)
    names = arguments.runs or store.names()
    findings = find_secrets(store, names)
    if arguments.json:
        print(json.dumps([finding.model_dump() for finding in findings], indent=2))
    else:
        for found in findings:
            print(f"{found.run} {found.where}: {found.rule} ({found.count})")
        print(f"{len(names)} run(s) checked, {len(findings)} finding(s). Rules can miss secrets.")
    return int(bool(findings))


def _doctor(arguments: argparse.Namespace) -> int:
    checks = list(examine(arguments.root))
    for check in checks:
        print(f"{check.level:8}{check.text}")
    return int(any(check.level == "problem" for check in checks))


def _show[R: BaseModel](report: R, as_json: bool, render: Callable[[R], str]) -> None:
    print(report.model_dump_json(indent=2) if as_json else render(report))


def _say(message: str) -> None:
    print(f"replaydeck: {message}", file=sys.stderr)
