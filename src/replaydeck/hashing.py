"""Canonical JSON and content hashes. See the "Hashing" section of ADR-001."""

import hashlib
import json
import re
from collections.abc import Iterable
from typing import Any

from replaydeck.schema import CallRecord, Outcome

_SURROGATE = re.compile("[\ud800-\udfff]")


def to_json(value: Any, *, sort_keys: bool = False) -> str:
    """Write compact one-line JSON that keeps non-English text readable.

    Half of a broken emoji (a "lone surrogate") cannot be stored as UTF-8, so it is written as
    a ``\\uXXXX`` escape. ``NaN`` and ``Infinity`` are not JSON and raise ``ValueError``.
    """
    text = json.dumps(
        value,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
        sort_keys=sort_keys,
    )
    return _SURROGATE.sub(lambda match: f"\\u{ord(match.group()):04x}", text)


def content_hash(value: Any) -> str:
    """Hash a JSON value so that key order and spacing do not matter."""
    digest = hashlib.sha256(to_json(value, sort_keys=True).encode("utf-8"))
    return f"sha256:{digest.hexdigest()}"


def request_hash(name: str, request: dict[str, Any]) -> str:
    """Identity of a call: which provider or tool, and exactly what it was given."""
    return content_hash({"name": name, "request": request})


def outcome_hash(outcome: Outcome) -> str:
    """Identity of what a call produced."""
    return content_hash(outcome.model_dump(mode="json"))


def run_hash(calls: Iterable[CallRecord]) -> str:
    """Identity of a whole run: every field of every call, in order."""
    return content_hash([call.model_dump(mode="json") for call in calls])
