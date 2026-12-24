"""Estimate what a run cost, using prices from a file you provide. See ADR-003."""

import tomllib
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from replaydeck.errors import ReplaydeckError
from replaydeck.schema import CallRecord, Run

_TOKENS_PER_PRICE = 1_000_000


class Price(BaseModel):
    """Price of one million tokens."""

    model_config = ConfigDict(extra="forbid")

    input: float = Field(ge=0)
    output: float = Field(ge=0)


class PriceList(BaseModel):
    """The content of a price file."""

    model_config = ConfigDict(extra="forbid")

    currency: str = "USD"
    models: dict[str, Price]


class Cost(BaseModel):
    """An estimate. ``amount`` is ``None`` if any call could not be priced; ``missing`` says why."""

    currency: str
    amount: float | None
    missing: list[str] = Field(default_factory=list)


def load_prices(path: Path) -> PriceList:
    """Read a price file, for example::

    currency = "USD"
    [models."example-model"]
    input = 0.50
    output = 1.50
    """
    try:
        return PriceList.model_validate(tomllib.loads(path.read_text("utf-8")))
    except (OSError, tomllib.TOMLDecodeError, UnicodeDecodeError, ValidationError) as error:
        raise ReplaydeckError(f"cannot read prices from {path}: {error}") from error


def estimate_cost(run: Run, prices: PriceList) -> Cost:
    """Add up the calls. One unknown price leaves the whole run without an amount."""
    amount = 0.0
    missing: list[str] = []
    for call in run.calls:
        if call.kind == "tool" or call.failed:
            continue
        price = _find_price(call, prices)
        usage = call.summary.usage if call.summary else None
        if price is None:
            missing.append(f"no price for {_model(call)!r}")
        elif usage is None or usage.input_tokens is None or usage.output_tokens is None:
            missing.append(f"call #{call.seq} did not report its tokens")
        else:
            total = usage.input_tokens * price.input + usage.output_tokens * price.output
            amount += total / _TOKENS_PER_PRICE
    unique = list(dict.fromkeys(missing))
    return Cost(currency=prices.currency, amount=None if unique else amount, missing=unique)


def _find_price(call: CallRecord, prices: PriceList) -> Price | None:
    """Use the exact model that answered, or else the exact name that was asked for."""
    answered = call.summary.model if call.summary else None
    return prices.models.get(answered or "") or prices.models.get(_requested_model(call))


def _model(call: CallRecord) -> str:
    return (call.summary.model if call.summary else None) or _requested_model(call)


def _requested_model(call: CallRecord) -> str:
    body = call.request.get("body")
    return str(body.get("model")) if isinstance(body, dict) else ""


def format_cost(cost: Cost | None) -> str:
    """Show an estimate, or say that there is none."""
    if cost is None or cost.amount is None:
        return "unknown"
    return f"{cost.amount:.6f}".rstrip("0").rstrip(".") + f" {cost.currency}"
