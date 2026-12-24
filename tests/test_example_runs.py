"""The runs committed to this repository are public, so they are checked like any other file."""

from pathlib import Path

import pytest

from replaydeck.redact import Redactor
from replaydeck.store import RunStore

REPOSITORY = Path(__file__).parent.parent
STORE = RunStore(REPOSITORY / ".replaydeck")


def test_the_example_runs_are_the_ones_the_guide_lists():
    guide = (REPOSITORY / "docs" / "guide.md").read_text("utf-8")
    assert STORE.names()
    for name in STORE.names():
        assert f"| `{name}` |" in guide


@pytest.mark.parametrize("name", STORE.names())
def test_a_committed_run_is_complete_and_contains_no_secrets(name):
    run = STORE.load(name)
    assert not run.partial
    redactor = Redactor()
    assert redactor.value(run.model_dump()) == run.model_dump()
    for path in STORE.path(name).iterdir():
        redactor.text(path.read_text("utf-8"))
    assert redactor.counts == {}
