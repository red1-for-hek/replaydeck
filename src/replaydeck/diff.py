"""Compare two runs and show where behavior diverged.

A model that takes one different step usually changes everything after it. To separate the cause
from its effects, each changed step is marked by comparing its *input* first:

- ``origin``: the same input gave a different output, so behavior changed here;
- ``inherited``: the input was already different, so this may only be a consequence;
- ``unmatched``: only one of the runs made this call.
"""

from collections import Counter
from collections.abc import Iterator
from difflib import SequenceMatcher
from itertools import islice
from typing import Any, Literal

from pydantic import BaseModel

from replaydeck.hashing import content_hash
from replaydeck.jsondiff import MISSING, differences, excerpt, printable
from replaydeck.providers.base import parse_json
from replaydeck.schema import CallKind, CallRecord, LLMSummary, Run, ToolCall, Usage

Cause = Literal["origin", "inherited", "unmatched"]
Category = Literal[
    "input",
    "tool_sequence",
    "tool_arguments",
    "tool_result",
    "text",
    "finish_reason",
    "error",
    "response",
    "added",
    "removed",
    "model",
    "settings",
    "tokens",
]

# The parts of a request that tell the model what to do. Everything else is the model name or a
# setting, which people change on purpose when they compare runs.
_INPUT_FIELDS = ("messages", "tools", "tool_choice", "response_format", "format")
# These differ between almost any two models, so on their own they are not a divergence.
_INFORMATIONAL = frozenset({"model", "settings", "tokens"})
_MAX_LISTED = 5


class Change(BaseModel):
    """One difference inside a step. ``a`` and ``b`` are shortened for reading."""

    category: Category
    path: str = ""
    a: str
    b: str


class StepDiff(BaseModel):
    """A pair of matching calls, or a call that only one run made."""

    seq_a: int | None
    seq_b: int | None
    kind: CallKind
    name: str
    cause: Cause | None
    changes: list[Change]


class RunSide(BaseModel):
    """Totals for one of the two runs."""

    run: str
    models: list[str]
    calls: int
    usage: Usage


class RunDiff(BaseModel):
    """The full comparison. ``first_divergence`` and ``first_origin`` are indexes in ``steps``."""

    report_version: Literal[1] = 1
    a: RunSide
    b: RunSide
    diverged: bool
    first_divergence: int | None
    first_origin: int | None
    categories: dict[str, int]
    steps: list[StepDiff]


def diff_runs(a: Run, b: Run) -> RunDiff:
    """Line up the calls of two runs and classify every difference."""
    steps = [_compare(left, right) for left, right in _align(a.calls, b.calls)]
    diverging = [index for index, step in enumerate(steps) if step.cause]
    origins = [index for index, step in enumerate(steps) if step.cause == "origin"]
    categories = Counter(change.category for step in steps for change in step.changes)
    return RunDiff(
        a=_side(a),
        b=_side(b),
        diverged=bool(diverging),
        first_divergence=diverging[0] if diverging else None,
        first_origin=origins[0] if origins else None,
        categories=dict(sorted(categories.items())),
        steps=steps,
    )


def _side(run: Run) -> RunSide:
    manifest = run.manifest
    return RunSide(
        run=manifest.run, models=manifest.models, calls=manifest.call_count, usage=manifest.usage
    )


def _align(
    a: list[CallRecord], b: list[CallRecord]
) -> Iterator[tuple[CallRecord | None, CallRecord | None]]:
    """Pair up calls, allowing for calls that only one run made.

    The common beginning is paired first, call by call. Matching the longest similar stretch
    straight away could pair the first call of a short run with a later call of a long one, and
    so hide where they parted.
    """
    keys_a, keys_b = [_key(call) for call in a], [_key(call) for call in b]
    shared = 0
    while shared < min(len(a), len(b)) and keys_a[shared] == keys_b[shared]:
        yield a[shared], b[shared]
        shared += 1
    matcher = SequenceMatcher(None, keys_a[shared:], keys_b[shared:], autojunk=False)
    for tag, a1, a2, b1, b2 in matcher.get_opcodes():
        left, right = a[shared + a1 : shared + a2], b[shared + b1 : shared + b2]
        if tag == "equal":
            yield from zip(left, right, strict=True)
        else:
            yield from ((call, None) for call in left)
            yield from ((None, call) for call in right)


def _key(call: CallRecord) -> tuple[str, str, bool]:
    """What makes two calls comparable. Failed attempts pair only with failed attempts."""
    return call.kind, call.name if call.kind == "tool" else "", call.failed


def _compare(a: CallRecord | None, b: CallRecord | None) -> StepDiff:
    if a is None or b is None:
        return _unmatched(a, b)
    changes = list(_changes(a, b))
    cause: Cause | None = None
    if any(change.category not in _INFORMATIONAL for change in changes):
        cause = "origin" if content_hash(_input(a)) == content_hash(_input(b)) else "inherited"
    return StepDiff(
        seq_a=a.seq, seq_b=b.seq, kind=a.kind, name=a.name, cause=cause, changes=changes
    )


def _unmatched(a: CallRecord | None, b: CallRecord | None) -> StepDiff:
    call = a or b
    if call is None:
        raise ValueError("a step needs at least one call")
    shown = excerpt(_what_it_did(call), MISSING)[0]
    change = (
        Change(category="removed", a=shown, b="(not called)")
        if a
        else Change(category="added", a="(not called)", b=shown)
    )
    return StepDiff(
        seq_a=a.seq if a else None,
        seq_b=b.seq if b else None,
        kind=call.kind,
        name=call.name,
        cause="unmatched",
        changes=[change],
    )


def _what_it_did(call: CallRecord) -> Any:
    """The most useful short description of a call that has nothing to be compared with."""
    if call.kind == "tool":
        return call.request.get("arguments")
    if call.summary is None:
        return call.outcome.model_dump()
    return [tool.name for tool in call.summary.tool_calls] or call.summary.text


def _changes(a: CallRecord, b: CallRecord) -> Iterator[Change]:
    """Classify the differences between two matching calls."""
    if a.kind == "tool":
        yield from _list_changes("tool_arguments", a.request, b.request)
        category: Category = "error" if a.failed else "tool_result"
        yield from _list_changes(category, a.outcome.model_dump(), b.outcome.model_dump())
        return
    # Later inputs repeat the whole conversation, so one example of what changed is enough.
    yield from _list_changes("input", _input(a), _input(b), limit=1)
    yield from _setting_changes(a, b)
    if a.summary and b.summary and not a.failed:
        yield from _summary_changes(a.summary, b.summary)
    else:
        category = "error" if a.failed else "response"
        yield from _list_changes(category, a.outcome.model_dump(), b.outcome.model_dump())


def _setting_changes(a: CallRecord, b: CallRecord) -> Iterator[Change]:
    left, right = _settings(a), _settings(b)
    yield from _list_changes("model", left.pop("model", None), right.pop("model", None))
    yield from _list_changes("settings", left, right)


def _summary_changes(a: LLMSummary, b: LLMSummary) -> Iterator[Change]:
    """Compare what two models answered."""
    names_a, names_b = [call.name for call in a.tool_calls], [call.name for call in b.tool_calls]
    if names_a != names_b:
        yield Change(category="tool_sequence", a=_names(names_a), b=_names(names_b))
    else:
        for index, (left, right) in enumerate(zip(a.tool_calls, b.tool_calls, strict=True)):
            for change in _list_changes("tool_arguments", _arguments(left), _arguments(right)):
                path = f"{left.name}[{index}].{change.path}".rstrip(".")
                yield change.model_copy(update={"path": path})
    yield from _list_changes("text", a.text, b.text)
    yield from _list_changes("finish_reason", a.finish_reason, b.finish_reason)
    yield from _list_changes("tokens", a.usage.model_dump(), b.usage.model_dump())


def _list_changes(category: Category, a: Any, b: Any, limit: int = _MAX_LISTED) -> Iterator[Change]:
    for path, left, right in islice(differences(a, b), limit):
        shown_a, shown_b = excerpt(left, right)
        yield Change(category=category, path=path, a=shown_a, b=shown_b)


def _names(names: list[str]) -> str:
    return printable(names) if names else "(no tool call)"


def _arguments(call: ToolCall) -> Any:
    """Parse arguments so that spacing and key order do not count as differences."""
    return parse_json(call.arguments)[1]


def _settings(call: CallRecord) -> dict[str, Any]:
    body = call.request.get("body")
    if not isinstance(body, dict):
        return {}
    return {key: value for key, value in body.items() if key not in _INPUT_FIELDS}


def _input(call: CallRecord) -> Any:
    """What a call was given, without details that change from run to run by themselves."""
    body = call.request.get("body")
    if call.kind == "tool" or not isinstance(body, dict):
        return call.request
    found = {key: _without_empty(body[key]) for key in _INPUT_FIELDS if key in body}
    messages = found.get("messages")
    if isinstance(messages, list):
        found["messages"] = _normalise_messages(messages)
    return found


def _without_empty(value: Any) -> Any:
    """Drop fields such as ``refusal: null``, which some servers send and others leave out."""
    if isinstance(value, dict):
        return {
            key: _without_empty(item) for key, item in value.items() if item not in (None, [], "")
        }
    if isinstance(value, list):
        return [_without_empty(item) for item in value]
    return value


def _normalise_messages(messages: list[Any]) -> list[Any]:
    """Replace random tool-call ids with numbers and parse tool arguments."""
    numbers: dict[str, str] = {}

    def number(identifier: Any) -> str:
        return numbers.setdefault(str(identifier), f"call-{len(numbers)}")

    result: list[Any] = []
    for message in messages:
        if not isinstance(message, dict):
            result.append(message)
            continue
        message = dict(message)
        calls = message.get("tool_calls")
        if isinstance(calls, list):
            message["tool_calls"] = [_normalise_call(call, number) for call in calls]
        if "tool_call_id" in message:
            message["tool_call_id"] = number(message["tool_call_id"])
        result.append(message)
    return result


def _normalise_call(call: Any, number: Any) -> Any:
    if not isinstance(call, dict):
        return call
    call = dict(call)
    if "id" in call:
        call["id"] = number(call["id"])
    function = call.get("function")
    if isinstance(function, dict) and isinstance(function.get("arguments"), str):
        call["function"] = {**function, "arguments": parse_json(function["arguments"])[1]}
    return call


def render_text(diff: RunDiff) -> str:
    """Format a comparison for people."""
    lines = [
        f"{diff.a.run} -> {diff.b.run}",
        f"  models  {_models(diff.a)} -> {_models(diff.b)}",
        f"  calls   {diff.a.calls} -> {diff.b.calls}",
        f"  tokens  {_tokens(diff.a.usage)} -> {_tokens(diff.b.usage)}",
        "",
        _verdict(diff),
    ]
    for index, step in enumerate(diff.steps):
        if step.changes:
            lines += ["", *_render_step(index, step)]
    return "\n".join(lines)


def _verdict(diff: RunDiff) -> str:
    if diff.first_divergence is None:
        return "No divergence: both runs behaved the same."
    if diff.first_origin is None:
        return (
            f"The runs differ from step {diff.first_divergence}, but no step had the same input "
            "and a different output.\nThe prompt, the tools or the program changed, so the models "
            "cannot be compared directly."
        )
    later = sum(step.cause == "inherited" for step in diff.steps[diff.first_origin :])
    unmatched = sum(step.cause == "unmatched" for step in diff.steps)
    return (
        f"Behavior diverged at step {diff.first_origin}: same input, different output.\n"
        f"After it: {later} step(s) with changed input, {unmatched} call(s) made by only one run."
    )


def _render_step(index: int, step: StepDiff) -> Iterator[str]:
    title = "model call" if step.kind == "llm" else f"tool {step.name}"
    notes = {
        "origin": "ORIGIN - same input, different output",
        "inherited": "inherited - input already differed",
        "unmatched": "unmatched - only one run made this call",
        None: "same behavior",
    }
    yield f"step {index}  {title}  [{notes[step.cause]}]"
    for change in step.changes:
        label = f"{change.category} {change.path}".strip()
        if change.category in ("added", "removed"):
            side = change.a if change.category == "removed" else change.b
            yield f"    {label} {side}".rstrip()
        elif len(label) + len(change.a) + len(change.b) <= 80:
            yield f"    {label}: {change.a} -> {change.b}"
        else:
            yield from (f"    {label}:", f"      a: {change.a}", f"      b: {change.b}")


def _models(side: RunSide) -> str:
    return printable(", ".join(side.models) or "none")[1:-1]


def _tokens(usage: Usage) -> str:
    if usage.input_tokens is None and usage.output_tokens is None:
        return "not reported"
    return f"{usage.input_tokens or 0} in / {usage.output_tokens or 0} out"
