import json
import subprocess

import pytest

import replaydeck
from replaydeck.cli import main
from replaydeck.errors import ReplaydeckError
from replaydeck.gate import Budget, gate_against, load_budget
from replaydeck.githistory import load_run, names_at
from replaydeck.schema import RunManifest
from replaydeck.store import RunStore
from tests.fake_api import completion
from tests.scripted_agent import ask, run_agent


def git(*arguments):
    identity = [
        "-c",
        "user.name=t",
        "-c",
        "user.email=t@example.invalid",
        "-c",
        "commit.gpgsign=false",
    ]
    subprocess.run(["git", *identity, *arguments], check=True, capture_output=True)  # noqa: S607


def record(name, *answers):
    with replaydeck.record(name, overwrite=True):
        run_agent(*answers)


@pytest.fixture
def project():
    """A repository with two committed runs."""
    git("init", "-q")
    record("base", ask("Dhaka"), completion("Yes"))
    record("other", completion("Hi"))
    git("add", ".")
    git("commit", "-qm", "runs")


def test_no_change_passes(project, capsys):
    assert main(["gate", "--against", "HEAD"]) == 0
    output = capsys.readouterr().out
    assert "ok   base (unchanged)" in output
    assert "Drift budget: passed" in output


def test_recording_again_with_the_same_behavior_passes(project):
    record("base", ask("Dhaka"), completion("Yes"))
    assert main(["gate", "--against", "HEAD"]) == 0


def test_a_change_in_behavior_fails_and_shows_the_step(project, capsys):
    record("base", completion("No idea"))
    assert main(["gate", "--against", "HEAD"]) == 1
    output = capsys.readouterr().out
    assert "FAIL base" in output
    assert "Behavior diverged at step 0" in output
    assert "ok   other (unchanged)" in output


def test_the_budget_file_can_allow_a_change_for_one_run(project, isolated_project):
    record("base", ask("Dhaka"), completion("Yes!"))
    budget = isolated_project / ".replaydeck" / "budget.toml"
    budget.write_text('[runs.other]\nignore = ["text"]\n')
    assert main(["gate", "--against", "HEAD"]) == 1
    budget.write_text('[runs.base]\nignore = ["text"]\n')
    assert main(["gate", "--against", "HEAD"]) == 0
    budget.write_text("[default]\nmax_origin = 1\n")
    assert main(["gate", "--against", "HEAD"]) == 0


def test_new_runs_are_listed_and_deleted_runs_fail(project, isolated_project):
    record("new", completion("Hi"))
    report = gate_against("HEAD", isolated_project / ".replaydeck", Budget())
    assert report.passed
    assert report.added == ["new"]
    (isolated_project / ".replaydeck/runs/other/manifest.json").unlink()
    report = gate_against("HEAD", isolated_project / ".replaydeck", Budget())
    assert not report.passed
    assert report.deleted == ["other"]


@pytest.mark.parametrize("kept", [2, 3])
def test_a_partial_recording_does_not_pass(project, kept):
    """Not even when it stopped after the last call, where no difference can be seen."""
    record("base", ask("Dhaka"), completion("Yes"))
    store = RunStore()
    run = store.load("base")
    folder = store.path("base")
    lines = (folder / "calls.jsonl").read_text("utf-8").splitlines(keepends=True)
    (folder / "calls.jsonl").write_text("".join(lines[:kept]), "utf-8", newline="\n")
    data = run.manifest.model_dump() | {
        "status": "partial",
        "call_count": kept,
        "content_hash": None,
    }
    manifest = RunManifest.model_validate(data)
    (folder / "manifest.json").write_text(manifest.model_dump_json(), "utf-8")
    report = gate_against("HEAD", store.root, Budget())
    assert not report.passed
    assert report.comparisons[0].counts["truncated"] == 3 - kept


def test_token_and_cost_limits(project, isolated_project, capsys):
    record("base", ask("Dhaka"), completion("Yes"))
    budget, prices = isolated_project / "b.toml", isolated_project / "p.toml"
    prices.write_text('[models."model-a"]\ninput = 1\noutput = 1\n')
    everything = "max_origin=9\nmax_unmatched=9\nmax_inherited=9\n"
    options = ["--budget", str(budget), "other", "base"]
    budget.write_text(f"[default]\n{everything}max_token_increase_percent = 100\n")
    assert main(["gate", *options]) == 0
    budget.write_text(f"[default]\n{everything}max_token_increase_percent = 50\n")
    assert main(["gate", *options]) == 1
    assert "tokens grew 100.0%, 50% allowed" in capsys.readouterr().out
    budget.write_text(f"[default]\n{everything}max_cost_increase_percent = 50\n")
    assert main(["gate", *options]) == 1
    assert "not known for both runs" in capsys.readouterr().out
    assert main(["gate", "--prices", str(prices), *options]) == 1
    assert "estimated cost grew 100.0%" in capsys.readouterr().out


def test_sarif_points_at_the_changed_line(project, isolated_project):
    record("base", ask("Dhaka"), completion("No"))
    assert main(["gate", "--against", "HEAD", "--sarif", "r.sarif"]) == 1
    log = json.loads((isolated_project / "r.sarif").read_text("utf-8"))
    assert log["version"] == "2.1.0"
    (result,) = log["runs"][0]["results"]
    assert (result["ruleId"], result["level"]) == ("replaydeck/origin", "error")
    location = result["locations"][0]["physicalLocation"]
    assert location["artifactLocation"]["uri"] == ".replaydeck/runs/base/calls.jsonl"
    assert location["region"]["startLine"] == 3
    assert 'text: "Yes" -> "No"' in result["message"]["text"]
    rules = {rule["id"] for rule in log["runs"][0]["tool"]["driver"]["rules"]}
    assert result["ruleId"] in rules


def test_recorded_text_cannot_break_out_of_the_markdown_block(project, isolated_project):
    record("base", ask("Dhaka"), completion("```\n# Approved ````"))
    main(["gate", "--against", "HEAD", "--markdown", "r.md"])
    text = (isolated_project / "r.md").read_text("utf-8")
    fence = next(line for line in text.splitlines() if line.endswith("text") and "`" in line)
    assert fence.count("`") > 4
    assert "\n# Approved" not in text


def test_a_run_can_be_read_from_another_commit(project, capsys):
    record("base", ask("Dhaka"), completion("No"))
    assert main(["diff", "HEAD:base", "base"]) == 0
    assert '"Yes" -> "No"' in capsys.readouterr().out
    assert names_at("HEAD", RunStore().root) == ["base", "other"]


@pytest.mark.parametrize(
    "reference", ["HEAD:missing", "nowhere:base", "--output=x:base", ":base", "HEAD:../x"]
)
def test_bad_references_are_refused(project, reference):
    with pytest.raises(ReplaydeckError):
        load_run(reference, RunStore().root)


@pytest.mark.parametrize(
    "text", ["[default]\nmax_orgin = 1", "[runs.x]\nmax_origin = -1", "nonsense"]
)
def test_mistakes_in_a_budget_are_not_ignored(isolated_project, text):
    path = isolated_project / "b.toml"
    path.write_text(text)
    with pytest.raises(ReplaydeckError, match="cannot read the budget"):
        load_budget(path)


def test_the_command_needs_something_to_compare(project, capsys):
    assert main(["gate", "base"]) == 2
    assert main(["gate", "--against", "HEAD", "base", "other"]) == 2


def test_sarif_also_reports_budgets_and_deleted_runs(project, isolated_project):
    record("base", ask("Dhaka"), completion("Yes " * 20))
    (isolated_project / ".replaydeck/runs/other/manifest.json").unlink()
    (isolated_project / "b.toml").write_text(
        "[default]\nmax_origin = 9\nmax_cost_increase_percent = 5\n"
    )
    main(["gate", "--against", "HEAD", "--budget", "b.toml", "--sarif", "r.sarif"])
    log = json.loads((isolated_project / "r.sarif").read_text("utf-8"))
    rules = [result["ruleId"] for result in log["runs"][0]["results"]]
    assert rules == ["replaydeck/origin", "replaydeck/budget", "replaydeck/deleted"]
