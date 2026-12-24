import zipfile

import pytest

from replaydeck import bundle
from replaydeck.cli import main
from replaydeck.errors import IntegrityError, ReplaydeckError, RunExistsError
from replaydeck.store import RunStore


@pytest.fixture
def packed(make_run, isolated_project):
    RunStore().save(make_run("one"))
    RunStore().save(make_run("two", values=("a", "b")))
    path = isolated_project / "runs.tape"
    bundle.export_runs(RunStore(), ["two", "one"], path)
    return path


def test_runs_survive_export_and_import(packed, capsys):
    assert main(["import", "--root", "other", str(packed)]) == 0
    for name in ("one", "two"):
        assert RunStore("other").load(name) == RunStore().load(name)


def test_the_same_runs_give_the_same_bytes(packed, isolated_project):
    again = isolated_project / "again.tape"
    assert main(["export", str(again), "one", "two", "one"]) == 0
    assert again.read_bytes() == packed.read_bytes()


def test_an_existing_run_is_kept_unless_told_otherwise(packed):
    before = RunStore().load("one")
    with pytest.raises(RunExistsError):
        bundle.import_runs(RunStore(), packed)
    assert RunStore().load("one") == before
    assert bundle.import_runs(RunStore(), packed, overwrite=True) == ["one", "two"]


@pytest.mark.parametrize(
    "name",
    ["../evil", "runs/../evil/calls.jsonl", "runs/one/extra.txt", "/etc/x", "runs/CON/calls.jsonl"],
)
def test_unexpected_files_are_refused(isolated_project, name):
    path = isolated_project / "bad.tape"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(name, "x")
    with pytest.raises(ReplaydeckError):
        bundle.import_runs(RunStore("other"), path)
    assert not (isolated_project / "other").exists()


def test_a_changed_run_is_refused_and_nothing_is_added(packed, isolated_project):
    path = isolated_project / "changed.tape"
    with zipfile.ZipFile(packed) as old, zipfile.ZipFile(path, "w") as new:
        for name in old.namelist():
            text = old.read(name)
            new.writestr(name, text.replace(b'"a"', b'"z"') if "two" in name else text)
    with pytest.raises(IntegrityError):
        bundle.import_runs(RunStore("other"), path)
    assert RunStore("other").names() == []


def test_an_archive_that_unpacks_to_too_much_is_refused(packed, monkeypatch):
    monkeypatch.setattr(bundle, "MAX_UNPACKED_BYTES", 100)
    with pytest.raises(IntegrityError, match="too large"):
        bundle.import_runs(RunStore("other"), packed)


def test_a_file_that_is_not_a_bundle_is_explained(isolated_project, capsys):
    (isolated_project / "x.tape").write_text("hello")
    assert main(["import", "x.tape"]) == 2
    assert "cannot read x.tape" in capsys.readouterr().err
    with zipfile.ZipFile(isolated_project / "empty.tape", "w"):
        pass
    assert main(["import", "empty.tape"]) == 2
