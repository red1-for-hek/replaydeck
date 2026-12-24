import json

import pytest

import replaydeck
from replaydeck.cli import main
from replaydeck.errors import ReplaydeckError
from replaydeck.pricing import Cost, estimate_cost, format_cost, load_prices
from replaydeck.store import RunStore
from tests.fake_api import completion
from tests.scripted_agent import run_agent

PRICES = '[models."model-a"]\ninput = 1.0\noutput = 2.0\n'


@pytest.fixture
def prices(isolated_project):
    path = isolated_project / "prices.toml"
    path.write_text(PRICES)
    return path


def record(name, **answer):
    with replaydeck.record(name):
        run_agent(completion("Hi", **answer))
    return RunStore().load(name)


def test_cost_is_tokens_times_price(prices):
    """The fake server reports 7 input and 3 output tokens."""
    cost = estimate_cost(record("base"), load_prices(prices))
    assert cost.amount == pytest.approx((7 * 1 + 3 * 2) / 1_000_000)
    assert format_cost(cost) == "0.000013 USD"


def test_an_unknown_model_gives_no_amount(prices):
    """``model-a`` was asked for, so its price is used when the answer names an exact version."""
    assert estimate_cost(record("dated", model="model-a-2026"), load_prices(prices)).amount
    prices.write_text(PRICES.replace("model-a", "model"))
    cost = estimate_cost(record("base"), load_prices(prices))
    assert cost.amount is None
    assert cost.missing == ["no price for 'model-a'"]
    assert format_cost(cost) == "unknown"


def test_missing_token_counts_give_no_amount(prices, make_run):
    with replaydeck.record("base"):
        body = completion("Hi")
        del body["usage"]
        run_agent(body)
    cost = estimate_cost(RunStore().load("base"), load_prices(prices))
    assert cost.missing == ["call #0 did not report its tokens"]
    assert estimate_cost(make_run(), load_prices(prices)).amount == 0


def test_diff_shows_the_estimate_only_when_prices_are_given(prices, capsys):
    record("a")
    record("b", model="model-a-2026")
    main(["diff", "a", "b"])
    assert "cost" not in capsys.readouterr().out
    main(["diff", "--prices", str(prices), "a", "b"])
    assert "cost    0.000013 USD -> 0.000013 USD (estimate)" in capsys.readouterr().out
    main(["diff", "--json", "--prices", str(prices), "a", "b"])
    assert json.loads(capsys.readouterr().out)["a"]["cost"]["currency"] == "USD"


@pytest.mark.parametrize(
    "text", ["not toml", "[models.x]\ninput = 1", "[models.x]\ninput = -1\noutput=1"]
)
def test_a_bad_price_file_is_explained(prices, text):
    prices.write_text(text)
    with pytest.raises(ReplaydeckError, match="cannot read prices"):
        load_prices(prices)


def test_large_and_small_amounts_are_readable():
    assert format_cost(Cost(currency="USD", amount=12.5)) == "12.5 USD"
    assert format_cost(Cost(currency="USD", amount=0)) == "0 USD"
