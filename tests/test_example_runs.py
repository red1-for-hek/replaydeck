"""The runs committed to this repository are public, so they are checked like any other file."""

import shutil
from pathlib import Path

import pytest

from replaydeck.cli import main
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


def test_runs_from_the_first_version_can_still_be_read():
    """The migration policy in ADR-001 relies on these runs staying in the old format."""
    assert {STORE.load(name).manifest.schema_version for name in STORE.names()} == {1}


def test_the_canary_walkthrough_in_the_readme(isolated_project, capsys):
    """The gullible scripted model repeats the marker and the careful one does not."""
    shutil.copytree(STORE.root, isolated_project / ".replaydeck")
    agent = str(REPOSITORY / "examples" / "weather_agent" / "agent.py")
    assert main(["canary", "plant", "weather-careful", "trap", "--call", "1"]) == 0
    for model, expected in (("scripted-gullible", 1), ("scripted-careful", 0)):
        assert main(["fork", "trap", model, agent, "--model", model]) == 0
        assert "[tool]" not in capsys.readouterr().out
        assert main(["canary", "check", model]) == expected
