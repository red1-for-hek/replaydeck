"""Describe how two JSON values differ, in a form that is safe to print."""

import re
from collections.abc import Iterator
from typing import Any

from replaydeck.hashing import to_json

_CONTROL = re.compile("[\x7f-\x9f\u2028\u2029\u202a-\u202e\u2066-\u2069]")


class Missing:
    """Marks a value that exists on only one side."""


MISSING = Missing()


def differences(a: Any, b: Any, path: str = "") -> Iterator[tuple[str, Any, Any]]:
    """Yield ``(path, a, b)`` for every place where the two values differ."""
    if isinstance(a, dict) and isinstance(b, dict):
        for key in [*a, *(key for key in b if key not in a)]:
            child = f"{path}.{key}" if path else key
            yield from differences(a.get(key, MISSING), b.get(key, MISSING), child)
    elif isinstance(a, list) and isinstance(b, list):
        for index in range(max(len(a), len(b))):
            left = a[index] if index < len(a) else MISSING
            right = b[index] if index < len(b) else MISSING
            yield from differences(left, right, f"{path}[{index}]")
    elif a is MISSING or b is MISSING or to_json(a) != to_json(b):
        yield path, a, b


def excerpt(a: Any, b: Any, width: int = 80) -> tuple[str, str]:
    """Shorten two different values, keeping the first difference visible."""
    left, right = printable(a), printable(b)
    start = 0
    while start < min(len(left), len(right)) and left[start] == right[start]:
        start += 1
    begin = 0 if start < width // 2 else start - width // 4
    return _shorten(left, begin, width), _shorten(right, begin, width)


def printable(value: Any) -> str:
    """Show a value as one line of JSON without characters that could control a terminal."""
    if value is MISSING:
        return "(absent)"
    return _CONTROL.sub(lambda match: f"\\u{ord(match.group()):04x}", to_json(value))


def _shorten(text: str, begin: int, width: int) -> str:
    end = begin + width
    return ("..." if begin else "") + text[begin:end] + ("..." if end < len(text) else "")
