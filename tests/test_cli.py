import json
import subprocess
import sys
from pathlib import Path

import pytest

from replaydeck.cli import main

AGENT = """
import sys
import replaydeck

@replaydeck.tool
def look_up(city):
    print("tool ran")
    return f"{city} is sunny"

if __name__ == "__main__":
    print(look_up(sys.argv[1] if len(sys.argv) > 1 else "Dhaka"))
"""


@pytest.fixture
def agent(isolated_project):
    (isolated_project / "agent.py").write_text(AGENT)
    return "agent.py"


def test_record_replay_and_inspect(agent, capsys):
    assert main(["record", "--meta", "task=demo", "base", agent, "Sylhet"]) == 0
    captured = capsys.readouterr()
    assert captured.out == "tool ran\nSylhet is sunny\n"
    assert "recorded 1 call(s) as 'base'" in captured.err

    assert main(["replay", "base", agent, "Sylhet"]) == 0
    assert capsys.readouterr().out == "Sylhet is sunny\n"

    assert main(["inspect", "base"]) == 0
    output = capsys.readouterr().out
    assert "integrity check passed" in output
    assert "task=demo" in output
    assert 'look_up {"city":"Sylhet"} -> "Sylhet is sunny"' in output

    assert main(["inspect"]) == 0
    assert capsys.readouterr().out == "base\n"
    assert main(["inspect", "--json", "base"]) == 0
    assert json.loads(capsys.readouterr().out)["manifest"]["run"] == "base"


def test_drift_is_reported_with_exit_code_1(agent, capsys):
    main(["record", "base", agent, "Sylhet"])
    capsys.readouterr()
    assert main(["replay", "base", agent, "Khulna"]) == 1
    captured = capsys.readouterr()
    assert "drift" in captured.err
    assert "Traceback" not in captured.err
    assert main(["replay", "--fuzzy", "base", agent, "Khulna"]) == 0
    captured = capsys.readouterr()
    assert captured.out == "Sylhet is sunny\n"
    assert "drift at call #0" in captured.err


def test_live_tools_print_a_warning_and_run_the_tool(agent, capsys):
    main(["record", "base", agent])
    capsys.readouterr()
    assert main(["replay", "--live-tools", "base", agent]) == 0
    captured = capsys.readouterr()
    assert "WARNING" in captured.err
    assert "tool ran" in captured.out


def test_diff_prints_text_or_json_and_can_set_the_exit_code(isolated_project, capsys):
    script = isolated_project / "agent.py"
    script.write_text(AGENT)
    main(["record", "a", "agent.py"])
    script.write_text(AGENT.replace("sunny", "wet"))
    main(["record", "b", "agent.py"])
    capsys.readouterr()
    assert main(["diff", "a", "b"]) == 0
    assert "ORIGIN" in capsys.readouterr().out
    assert main(["diff", "--exit-code", "a", "b"]) == 1
    capsys.readouterr()
    assert main(["diff", "--exit-code", "--json", "a", "a"]) == 0
    assert json.loads(capsys.readouterr().out)["diverged"] is False


@pytest.mark.parametrize(
    ("ending", "code"),
    [("sys.exit(3)", 3), ("sys.exit('stopped')", 1), ("1 / 0", 1)],
)
def test_a_failing_program_leaves_a_partial_run_and_its_code_is_returned(
    isolated_project, capsys, ending, code
):
    (isolated_project / "agent.py").write_text(f"{AGENT}    {ending}\n")
    assert main(["record", "base", "agent.py"]) == code
    assert "failed with exit code" in capsys.readouterr().err
    assert main(["inspect"]) == 0
    assert capsys.readouterr().out == "base  (partial)\n"


def test_a_crash_during_replay_is_not_called_drift(isolated_project, capsys):
    script = isolated_project / "agent.py"
    script.write_text(AGENT + "    look_up('again')\n")
    main(["record", "base", "agent.py"])
    script.write_text(AGENT + "    1 / 0\n")
    capsys.readouterr()
    assert main(["replay", "base", "agent.py"]) == 1
    errors = capsys.readouterr().err
    assert "ZeroDivisionError" in errors
    assert "drift" not in errors


def test_a_successful_sys_exit_is_saved(isolated_project):
    (isolated_project / "agent.py").write_text(f"{AGENT}    sys.exit(0)\n")
    assert main(["record", "base", "agent.py"]) == 0


def test_a_module_can_be_run(isolated_project, capsys):
    (isolated_project / "agent_module.py").write_text(AGENT)
    assert main(["record", "base", "-m", "agent_module", "Khulna"]) == 0
    assert "Khulna is sunny" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        (["replay", "missing", "agent.py"], "no run named 'missing'"),
        (["record", "base", "nothing.py"], "program not found: nothing.py"),
        (["record", "base"], "program not found"),
        (["record", "base", "--overwrite", "agent.py"], "before the run name"),
        (["record", "Bad Name", "agent.py"], "invalid run name"),
        (["record", "--meta", "oops", "base", "agent.py"], "KEY=VALUE"),
    ],
)
def test_mistakes_get_a_short_message_and_exit_code_2(agent, capsys, arguments, message):
    assert main(arguments) == 2
    errors = capsys.readouterr().err
    assert message in errors
    assert "Traceback" not in errors
    assert not (Path(".replaydeck") / "runs").exists()


def test_the_command_can_be_started_as_a_module():
    result = subprocess.run(
        [sys.executable, "-m", "replaydeck.cli", "--version"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.startswith("replaydeck ")
