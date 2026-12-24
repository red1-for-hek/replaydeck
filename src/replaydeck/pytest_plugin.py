"""Use recorded runs as regression tests.

    @pytest.mark.replaydeck("weather-baseline")
    def test_agent():
        assert "umbrella" in run_agent("Dhaka")

``pytest`` replays the run. ``pytest --tape-update`` runs the test live and records it again.
"""

from collections.abc import Generator
from pathlib import Path

import pytest


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.getgroup("replaydeck").addoption(
        "--tape-update",
        action="store_true",
        help="run marked tests live and record them again instead of replaying",
    )
    parser.addini("replaydeck_root", "folder with recorded runs", default=".replaydeck")


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers",
        "replaydeck(run, mode='strict'): replay this recorded run while the test body runs",
    )


@pytest.hookimpl(wrapper=True)
def pytest_runtest_call(item: pytest.Item) -> Generator[None, object, object]:
    """Open a session around the test body. A test that fails never replaces a complete one."""
    marker = item.get_closest_marker("replaydeck")
    if marker is None:
        return (yield)
    # Imported here so that projects which do not use the marker pay nothing for the plugin.
    from replaydeck.errors import RunNotFoundError
    from replaydeck.record import record
    from replaydeck.replay import replay

    if (
        len(marker.args) != 1
        or not isinstance(marker.args[0], str)
        or set(marker.kwargs) - {"mode"}
    ):
        raise pytest.UsageError("use @pytest.mark.replaydeck('run-name', mode='strict')")
    name = marker.args[0]
    root = item.config.rootpath / Path(item.config.getini("replaydeck_root"))
    if item.config.getoption("--tape-update"):
        with record(name, root=root, overwrite=True, metadata={"test": item.nodeid}):
            return (yield)
    try:
        with replay(name, root=root, mode=marker.kwargs.get("mode", "strict")):
            return (yield)
    except RunNotFoundError as error:
        raise RunNotFoundError(f"{error}\nRecord it with: pytest --tape-update") from None
