"""Remove secrets before anything is hashed or stored.

Redaction works on patterns, so it reduces risk but cannot recognise every secret. Add your own
rules for anything specific to your organisation.
"""

import os
import re
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from itertools import count
from typing import Any

from replaydeck.hashing import content_hash

PLACEHOLDER = re.compile(r"\[REDACTED:[a-z0-9-]+\]")

# Fields whose whole value is secret. Compared without case, "_" or "-".
# "token" is left out on purpose: model responses use it for ordinary text (logprobs).
SENSITIVE_FIELDS = (
    "api_key",
    "x_api_key",
    "access_token",
    "auth_token",
    "refresh_token",
    "id_token",
    "client_secret",
    "secret_key",
    "private_key",
    "secret",
    "password",
    "passwd",
    "authorization",
    "cookie",
    "set_cookie",
)
_SENSITIVE = frozenset(name.replace("_", "") for name in SENSITIVE_FIELDS)
_FIELD = "(?:" + "|".join(name.replace("_", "[_-]?") for name in SENSITIVE_FIELDS) + ")"

_SECRET_VARIABLE = re.compile(
    r"(api_?key|secret|secret_key|access_key|private_key|token|password|passwd)$", re.IGNORECASE
)
# Short values such as "ollama" are placeholders, not secrets, and would match ordinary words.
_MINIMUM_KNOWN_SECRET = 12


@dataclass(frozen=True)
class Rule:
    """A named pattern. If it has a group, only that group is removed.

    ``quoted`` puts quotes around the label, for values that were bare numbers in JSON text.
    """

    name: str
    pattern: re.Pattern[str]
    quoted: bool = False

    def __post_init__(self) -> None:
        if not re.fullmatch(r"[a-z0-9-]+", self.name):
            raise ValueError(f"rule name {self.name!r} must use only a-z, 0-9 and '-'")


def _rule(name: str, pattern: str, *, quoted: bool = False) -> Rule:
    return Rule(name, re.compile(pattern), quoted)


# The "credential" rules come first: when two rules match the same text the earlier one names it,
# and this keeps JSON text and parsed JSON labelled in the same way.
DEFAULT_RULES: tuple[Rule, ...] = (
    _rule("credential", rf'(?i)"{_FIELD}"\s*:\s*"((?:\\.|[^"\\])+)"'),
    _rule("credential", rf'(?i)"{_FIELD}"\s*:\s*(-?\d[\d.eE+-]*)', quoted=True),
    _rule("credential", rf'(?i)\\"{_FIELD}\\"\s*:\s*\\"(.+?)\\"'),
    _rule("credential", rf"(?i)\b{_FIELD}\s*[:=]\s*[\"']?([^\s\"'\\,;&}}]{{8,}})"),
    _rule("private-key", r"(?s)-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*-----|\Z)"),
    _rule("anthropic-key", r"(?<![A-Za-z0-9])sk-ant-[A-Za-z0-9_-]{16,}"),
    _rule("openai-key", r"(?<![A-Za-z0-9])sk-[A-Za-z0-9_-]{16,}"),
    _rule("github-token", r"(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})"),
    _rule("gitlab-token", r"glpat-[A-Za-z0-9_-]{16,}"),
    _rule("aws-access-key", r"(?<![A-Z0-9])(?:AKIA|ASIA)[A-Z0-9]{16}"),
    _rule("google-key", r"AIza[A-Za-z0-9_-]{30,}"),
    _rule("slack-token", r"xox[a-z]-[A-Za-z0-9-]{10,}"),
    _rule("stripe-key", r"(?<![A-Za-z0-9])[sr]k_(?:live|test)_[A-Za-z0-9]{16,}"),
    _rule("groq-key", r"(?<![A-Za-z0-9])gsk_[A-Za-z0-9]{20,}"),
    _rule("huggingface-token", r"(?<![A-Za-z0-9])hf_[A-Za-z0-9]{20,}"),
    _rule("jwt", r"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]*"),
    _rule("bearer-token", r"(?i)\bbearer\s+([A-Za-z0-9._~+/=-]{16,})"),
    _rule("url-password", r"://[^/\s:@]{0,256}:([^/\s@]{1,256})@"),
    _rule(
        "email",
        r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9-]{1,63}(?:\.[A-Za-z0-9-]{1,63})+",
    ),
)


@dataclass(frozen=True)
class _Span:
    start: int
    end: int
    rule: str
    quoted: bool = False

    @property
    def replacement(self) -> str:
        label = f"[REDACTED:{self.rule}]"
        return f'"{label}"' if self.quoted else label


class Redactor:
    """Replaces secrets with labels such as ``[REDACTED:openai-key]``.

    Applying it twice gives the same result as applying it once. Replay relies on this, because
    recorded text is sent back through redaction when the program quotes it.
    """

    def __init__(self, extra_rules: Iterable[Rule] = ()) -> None:
        self.rules = DEFAULT_RULES + tuple(extra_rules)
        self.counts: Counter[str] = Counter()
        self._known: set[str] = set()

    @property
    def fingerprint(self) -> str:
        """Identifies the rules, so a later change of rules can be explained. Holds no secrets."""
        rules = [[rule.name, rule.pattern.pattern, rule.pattern.flags] for rule in self.rules]
        return content_hash({"rules": rules, "fields": list(SENSITIVE_FIELDS)})

    @property
    def known_secret_count(self) -> int:
        """Grows when a new secret is learned, which means older text must be checked again."""
        return len(self._known)

    def add_known_secret(self, value: str) -> None:
        """Also remove this exact value wherever it appears."""
        if len(value) >= _MINIMUM_KNOWN_SECRET:
            self._known.add(value)

    def add_environment_secrets(self, environment: Mapping[str, str] | None = None) -> None:
        """Learn the values of variables such as ``OPENAI_API_KEY`` or ``DB_PASSWORD``."""
        for name, value in (os.environ if environment is None else environment).items():
            if _SECRET_VARIABLE.search(name):
                self.add_known_secret(value)

    def text(self, text: str) -> str:
        """Redact one string."""
        return self._fragments([text])[0]

    def value(self, value: Any) -> Any:
        """Redact every string inside a JSON value and return a new value."""
        return _map_strings(value, (), lambda _path, text: self.text(text), self._field)

    def stream(self, events: list[Any]) -> list[Any]:
        """Redact streamed JSON events, including secrets split across several events.

        Text found at the same place in each event is joined, redacted as one string, and divided
        again, so the number and order of events do not change.
        """
        pieces: dict[tuple[Any, ...], list[str]] = defaultdict(list)

        def collect(path: tuple[Any, ...], text: str) -> str:
            pieces[path].append(text)
            return text

        for event in events:
            _map_strings(event, (), collect, lambda text: text)
        cleaned = {path: iter(self._fragments(texts)) for path, texts in pieces.items()}
        return [
            _map_strings(event, (), lambda path, _text: next(cleaned[path]), self._field)
            for event in events
        ]

    def _field(self, value: Any) -> Any:
        """Replace the whole value of a sensitive field."""
        if PLACEHOLDER.fullmatch(str(value)):
            return value
        self.counts["credential"] += 1
        return "[REDACTED:credential]"

    def _fragments(self, fragments: list[str]) -> list[str]:
        """Redact the joined fragments, repeating until nothing more is found."""
        while spans := self._find("".join(fragments)):
            self.counts.update(span.rule for span in spans)
            fragments = _cut(fragments, spans)
        return fragments

    def _find(self, text: str) -> list[_Span]:
        """Find secrets between labels that are already there, merging overlapping matches."""
        found: list[_Span] = []
        start = 0
        for label in PLACEHOLDER.finditer(text):
            found.extend(self._find_in_segment(text[start : label.start()], start))
            start = label.end()
        found.extend(self._find_in_segment(text[start:], start))
        found.sort(key=lambda span: (span.start, -span.end))  # stable: rule order breaks ties
        merged: list[_Span] = []
        for span in found:
            if merged and span.start < merged[-1].end:
                last = merged[-1]
                merged[-1] = _Span(last.start, max(last.end, span.end), last.rule, last.quoted)
            else:
                merged.append(span)
        return merged

    def _find_in_segment(self, segment: str, offset: int) -> Iterable[_Span]:
        for rule in self.rules:
            for match in rule.pattern.finditer(segment):
                start, end = match.span(1 if rule.pattern.groups else 0)
                if start < end:
                    yield _Span(offset + start, offset + end, rule.name, rule.quoted)
        for secret in self._known:
            for match in re.finditer(re.escape(secret), segment):
                yield _Span(offset + match.start(), offset + match.end(), "known-secret")


def _cut(fragments: list[str], spans: list[_Span]) -> list[str]:
    """Remove the spans from the fragments. Each label goes where its secret began."""
    result: list[str] = []
    offset = 0
    for fragment in fragments:
        end = offset + len(fragment)
        kept: list[str] = []
        cursor = offset
        for span in spans:
            if span.end <= offset or span.start >= end:
                continue
            if span.start >= offset:
                kept.append(fragment[cursor - offset : span.start - offset])
                kept.append(span.replacement)
            cursor = min(span.end, end)
        kept.append(fragment[cursor - offset :])
        result.append("".join(kept))
        offset = end
    return result


def _map_strings(
    value: Any,
    path: tuple[Any, ...],
    on_text: Callable[[tuple[Any, ...], str], str],
    on_sensitive: Callable[[Any], Any],
) -> Any:
    """Copy a JSON value, transforming its strings, its keys and its sensitive fields."""
    if isinstance(value, str):
        return on_text(path, value)
    if isinstance(value, list):
        return [
            _map_strings(item, (*path, _position(item, index)), on_text, on_sensitive)
            for index, item in enumerate(value)
        ]
    if isinstance(value, dict):
        result: dict[str, Any] = {}
        for key, item in value.items():
            new_key = _unused_key(on_text((*path, "key", key), key), result)
            if key.lower().replace("_", "").replace("-", "") in _SENSITIVE:
                result[new_key] = _map_sensitive(item, (*path, key), on_text, on_sensitive)
            else:
                result[new_key] = _map_strings(item, (*path, key), on_text, on_sensitive)
        return result
    return value


def _map_sensitive(
    value: Any,
    path: tuple[Any, ...],
    on_text: Callable[[tuple[Any, ...], str], str],
    on_sensitive: Callable[[Any], Any],
) -> Any:
    """Handle the value of a sensitive field.

    An object here is usually a tool schema describing a parameter called "password", so it is
    read normally instead of being removed.
    """
    if isinstance(value, dict):
        return _map_strings(value, path, on_text, on_sensitive)
    if isinstance(value, list):
        return [
            _map_sensitive(item, (*path, _position(item, index)), on_text, on_sensitive)
            for index, item in enumerate(value)
        ]
    if value is None or isinstance(value, bool) or value == "":
        return value
    return on_sensitive(value)


def _position(item: Any, index: int) -> Any:
    """Identify a list item by its own ``index`` field when it has one.

    Streams send parallel tool calls as one-item lists and use this field to tell them apart.
    """
    if isinstance(item, dict) and isinstance(item.get("index"), int):
        return ("index", item["index"])
    return index


def _unused_key(key: str, existing: Mapping[str, Any]) -> str:
    """Avoid losing data when two different keys become the same after redaction."""
    if key not in existing:
        return key
    return next(name for n in count(2) if (name := f"{key}~{n}") not in existing)
