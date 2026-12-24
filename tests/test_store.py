import json

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from replaydeck.errors import (
    DriftError,
    IntegrityError,
    ReplaydeckError,
    RunExistsError,
    RunNotFoundError,
)
from replaydeck.hashing import content_hash, to_json
from replaydeck.store import RunStore

json_values = st.recursive(
    st.none()
    | st.booleans()
    | st.integers()
    | st.floats(allow_nan=False, allow_infinity=False)
    # Every character, including lone surrogates and unusual line separators.
    | st.text(st.characters()),
    lambda children: (
        st.lists(children, max_size=4)
        | st.dictionaries(st.text(st.characters()), children, max_size=4)
    ),
    max_leaves=12,
)


@pytest.fixture
def store():
    return RunStore()


@settings(suppress_health_check=[HealthCheck.function_scoped_fixture], deadline=None)
@given(values=st.lists(json_values, max_size=3))
def test_any_json_value_survives_saving_and_loading(store, make_run, values):
    run = make_run(values=values)
    store.save(run, overwrite=True)
    assert store.load("demo") == run


@given(json_values)
def test_canonical_json_is_one_line_of_valid_utf8(value):
    line = to_json(value)
    assert "\n" not in line
    assert json.loads(line.encode("utf-8")) == value


def test_hash_ignores_key_order_but_not_values():
    assert content_hash({"a": 1, "b": 2}) == content_hash({"b": 2, "a": 1})
    assert content_hash({"a": 1}) != content_hash({"a": 2})


@pytest.mark.parametrize("value", [float("nan"), float("inf")])
def test_values_that_are_not_json_cannot_be_hashed(value):
    with pytest.raises(ValueError, match="not JSON compliant"):
        content_hash(value)


def test_non_english_text_stays_readable_on_disk(store, make_run):
    folder = store.save(make_run(values=["ঢাকায় বৃষ্টি"]))
    assert "ঢাকায় বৃষ্টি" in (folder / "calls.jsonl").read_text(encoding="utf-8")


def test_a_changed_outcome_is_detected(store, make_run):
    calls = store.save(make_run()) / "calls.jsonl"
    calls.write_text(calls.read_text().replace("sunny", "rainy"))
    with pytest.raises(IntegrityError, match="outcome of call #0 was changed"):
        store.load("demo")


def test_a_changed_request_is_detected(store, make_run):
    calls = store.save(make_run()) / "calls.jsonl"
    calls.write_text(calls.read_text().replace("Dhaka", "Sylhet"))
    with pytest.raises(IntegrityError, match="request of call #0 was changed"):
        store.load("demo")


def test_changed_timing_is_detected(store, make_run):
    calls = store.save(make_run()) / "calls.jsonl"
    calls.write_text(calls.read_text().replace('"duration_ms":1', '"duration_ms":2'))
    with pytest.raises(IntegrityError, match="does not match"):
        store.load("demo")


def test_missing_and_reordered_calls_are_detected(store, make_run):
    calls = store.save(make_run(values=["a", "b"])) / "calls.jsonl"
    first, second = calls.read_text().splitlines(keepends=True)
    calls.write_text(first)
    with pytest.raises(IntegrityError, match="does not match"):
        store.load("demo")
    calls.write_text(second + first)
    with pytest.raises(IntegrityError, match="expected call #0"):
        store.load("demo")


@pytest.mark.parametrize("content", ["not json\n", '{"seq": 0}\n', "[]\n"])
def test_an_unreadable_file_is_an_integrity_error(store, make_run, content):
    (store.save(make_run()) / "calls.jsonl").write_text(content)
    with pytest.raises(IntegrityError, match="unreadable"):
        store.load("demo")


def test_integrity_errors_count_as_drift():
    assert issubclass(IntegrityError, DriftError)


def test_windows_line_endings_are_not_treated_as_tampering(store, make_run):
    run = make_run(values=["a", "b"])
    for path in store.save(run).iterdir():
        path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))
    assert store.load("demo") == run


def test_a_newer_schema_version_is_refused_clearly(store, make_run):
    manifest = store.save(make_run()) / "manifest.json"
    manifest.write_text(manifest.read_text().replace('"schema_version": 2', '"schema_version": 9'))
    with pytest.raises(ReplaydeckError, match="uses schema version 9"):
        store.load("demo")


def test_existing_runs_are_protected(store, make_run):
    store.save(make_run(values=["old"]))
    with pytest.raises(RunExistsError):
        store.save(make_run(values=["new"]))
    store.save(make_run(values=["new"]), overwrite=True)
    assert store.load("demo") == make_run(values=["new"])


def test_a_failed_overwrite_keeps_the_previous_run(store, make_run, monkeypatch):
    store.save(make_run(values=["old"]))
    monkeypatch.setattr(
        "replaydeck.store._write_manifest", lambda *_: (_ for _ in ()).throw(OSError("disk full"))
    )
    with pytest.raises(OSError, match="disk full"):
        store.save(make_run(values=["new"]), overwrite=True)
    assert store.load("demo") == make_run(values=["old"])
    assert not (store.root / "tmp").exists()


def test_a_missing_run_lists_what_is_available(store, make_run):
    store.save(make_run("weather"))
    with pytest.raises(RunNotFoundError, match="available: weather"):
        store.load("wether")


@pytest.mark.parametrize(
    "name", ["", "../escape", "a/b", "a\\b", "UPPER", ".hidden", "trailing.", "con", "nul.txt"]
)
def test_unsafe_run_names_are_refused(store, name):
    with pytest.raises(ReplaydeckError, match="invalid run name"):
        store.path(name)
