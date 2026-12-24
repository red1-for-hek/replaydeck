import subprocess

import pytest

from replaydeck.cli import main
from replaydeck.store import RunStore

SECRET = "sk-" + "b" * 40


def test_redact_check_names_the_place_but_never_the_secret(make_run, capsys):
    RunStore().save(make_run("clean"))
    assert main(["redact-check"]) == 0
    RunStore().save(make_run("leaky", values=("fine", SECRET)))
    capsys.readouterr()
    assert main(["redact-check"]) == 1
    captured = capsys.readouterr()
    assert "leaky call #1: openai-key (1)" in captured.out
    assert SECRET not in captured.out + captured.err
    assert main(["redact-check", "clean"]) == 0


def test_redact_check_knows_the_secrets_in_the_environment(make_run, monkeypatch):
    RunStore().save(make_run(values=("the words are horse-battery",)))
    assert main(["redact-check"]) == 0
    monkeypatch.setenv("DB_PASSWORD", "horse-battery")
    assert main(["redact-check"]) == 1


def test_doctor_on_an_empty_project(capsys):
    assert main(["doctor"]) == 0
    assert "no runs" in capsys.readouterr().out


@pytest.mark.parametrize("damage", ["secret", "edit"])
def test_doctor_reports_problems(make_run, capsys, damage):
    RunStore().save(make_run(values=(SECRET if damage == "secret" else "sunny",)))
    if damage == "edit":
        path = RunStore().path("demo") / "calls.jsonl"
        path.write_text(path.read_text("utf-8").replace("sunny", "rainy"), "utf-8")
    assert main(["doctor"]) == 1
    output = capsys.readouterr().out
    assert ("possible secrets in demo" if damage == "secret" else "was changed") in output
    assert SECRET not in output


def test_doctor_notices_that_git_ignores_the_runs(make_run, isolated_project, capsys):
    subprocess.run(["git", "init", "-q"], check=True)  # noqa: S607
    (isolated_project / ".gitignore").write_text(".replaydeck/\n")
    RunStore().save(make_run())
    assert main(["doctor"]) == 0
    assert "git ignores .replaydeck" in capsys.readouterr().out
