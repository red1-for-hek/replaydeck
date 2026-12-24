import json

import pytest

from replaydeck import matrix
from replaydeck.cli import main
from replaydeck.errors import ReplaydeckError
from replaydeck.store import RunStore

AGENT = """
import json, os, sys
import httpx
import replaydeck

@replaydeck.tool
def look_up(city):
    print("tool ran")
    return "rain"

def server(request):
    model = json.loads(request.read())["model"]
    if model == "broken/model":
        raise SystemExit(3)
    message = {"role": "assistant", "content": model}
    usage = {"prompt_tokens": 10, "completion_tokens": 5}
    return httpx.Response(200, json={"model": model, "choices": [{"message": message}],
                                     "usage": usage})

model = sys.argv[1]
assert os.environ["REPLAYDECK_MODEL"] == model
look_up("Dhaka")
client = replaydeck.http_client(transport=httpx.MockTransport(server))
client.post("http://m.test/chat/completions", json={"model": model, "messages": []})
"""


@pytest.fixture(autouse=True)
def agent(isolated_project):
    (isolated_project / "agent.py").write_text(AGENT)


def test_every_model_is_recorded_and_compared(capsys):
    models = ["--model", "a:1", "--model", "b", "--repeat", "2"]
    assert main(["matrix", *models, "--json", "m", "agent.py", "{model}"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert RunStore().names() == ["m.a-1.1", "m.a-1.2", "m.b.1", "m.b.2"]
    assert report["baseline"] == "m.a-1.1"
    assert [cell["diverged"] for cell in report["cells"]] == [None, False, True, True]
    assert [cell["first_change"] for cell in report["cells"]] == [None, None, 1, 1]
    assert report["cells"][2]["answered_by"] == ["b"]
    assert report["tool_paths"] == {"a:1": 1, "b": 1}
    assert RunStore().load("m.b.1").manifest.metadata == {"model": "b"}


def test_a_failing_model_does_not_stop_the_others(capfd):
    models = ["--model", "broken/model", "--model", "b"]
    assert main(["matrix", *models, "m", "agent.py", "{model}"]) == 1
    output = capfd.readouterr().out
    assert "m.broken-model.1: no change before it stopped (PARTIAL)" in output
    assert "m.b.1: baseline" in output


def test_tools_can_be_taken_from_an_existing_run(capfd):
    main(["matrix", "--model", "a", "base", "agent.py", "{model}"])
    assert "tool ran" in capfd.readouterr().out
    options = ["--from", "base.a.1", "--model", "b"]
    assert main(["matrix", *options, "m", "agent.py", "{model}"]) == 0
    output = capfd.readouterr().out
    assert "tool ran" not in output
    assert "Baseline: base.a.1" in output
    assert RunStore().load("m.b.1").manifest.derived_from.source == "base.a.1"


def test_existing_runs_are_not_replaced_by_accident(capfd):
    command = ["matrix", "--model", "a", "m", "agent.py", "{model}"]
    assert main(command) == 0
    assert main(command) == 2
    assert "already exist: m.a.1" in capfd.readouterr().err
    assert main(["matrix", "--overwrite", *command[1:]]) == 0


def test_plans_refuse_unclear_names():
    assert matrix.plan("m", ["org/Model:8B"], 1) == {"m.org-model-8b.1": "org/Model:8B"}
    with pytest.raises(ReplaydeckError, match="same run name"):
        matrix.plan("m", ["a/b", "a:b"], 1)
    with pytest.raises(ReplaydeckError, match="at least 1"):
        matrix.plan("m", ["a"], 0)


def test_fork_options_need_a_source(capsys):
    assert main(["matrix", "--model", "a", "--live-tools", "m", "agent.py"]) == 2
    assert "--from" in capsys.readouterr().err
