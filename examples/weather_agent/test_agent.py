"""The committed runs used as regression tests. They pass offline and run no tools.

To record them again after changing the agent on purpose:

    uv run pytest examples --tape-update
"""

import pytest
from agent import run_agent


@pytest.mark.replaydeck("weather-careful")
def test_the_careful_model_mentions_flooding(capsys):
    assert "flooding" in run_agent("Dhaka", "scripted-careful")
    assert "[tool]" not in capsys.readouterr().out


@pytest.mark.replaydeck("weather-hasty")
def test_the_hasty_model_misses_the_flooding_alert():
    assert "flooding" not in run_agent("Dhaka", "scripted-hasty")
