import pytest

pytest_plugins = ["pytester"]

TEST_FILE = """
import pytest
import replaydeck

@replaydeck.tool
def number():
    return {value}

@pytest.mark.replaydeck("numbers"{options})
def test_number():
    assert number() == {expected}
"""


@pytest.fixture
def project(pytester):
    def write(value, expected, options=""):
        pytester.makepyfile(TEST_FILE.format(value=value, expected=expected, options=options))
        return pytester

    return write


def test_record_then_replay(project):
    pytester = project(value=1, expected=1)
    pytester.runpytest_subprocess("--tape-update").assert_outcomes(passed=1)
    # The tool now returns something else, but replay still serves the recorded value.
    project(value=2, expected=1).runpytest_subprocess().assert_outcomes(passed=1)


def test_a_missing_run_explains_how_to_record_it(project):
    result = project(value=1, expected=1).runpytest_subprocess()
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(["*Record it with: pytest --tape-update*"])


def test_a_failing_test_does_not_replace_the_recording(project):
    project(value=1, expected=1).runpytest_subprocess("--tape-update")
    project(value=2, expected=1).runpytest_subprocess("--tape-update").assert_outcomes(failed=1)
    project(value=2, expected=1).runpytest_subprocess().assert_outcomes(passed=1)


def test_drift_fails_the_test(project):
    pytester = project(value=1, expected=1)
    pytester.runpytest_subprocess("--tape-update")
    pytester.makepyfile(
        TEST_FILE.format(value=1, expected=1, options="") + "    number()  # one call too many\n"
    )
    result = pytester.runpytest_subprocess()
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(["*DriftError*unexpected extra call*"])


def test_wrong_marker_arguments_are_explained(project):
    result = project(value=1, expected=1, options=", colour='red'").runpytest_subprocess()
    result.stdout.fnmatch_lines(["*use @pytest.mark.replaydeck*"])


def test_unmarked_tests_are_unaffected(pytester):
    pytester.makepyfile("def test_plain(): pass")
    pytester.runpytest_subprocess("--strict-markers").assert_outcomes(passed=1)


def test_async_tests_work_with_an_async_plugin(pytester):
    code = """
import pytest
import replaydeck

@pytest.fixture
def anyio_backend():
    return "asyncio"

@replaydeck.tool
async def number():
    return {value}

@pytest.mark.anyio
@pytest.mark.replaydeck("numbers")
async def test_number():
    assert await number() == 1
"""
    pytester.makepyfile(code.format(value=1))
    pytester.runpytest_subprocess("--tape-update").assert_outcomes(passed=1)
    pytester.makepyfile(code.format(value=2))
    pytester.runpytest_subprocess().assert_outcomes(passed=1)
