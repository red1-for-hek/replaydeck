"""Time record, replay, load and diff for a run with many tool calls.

    uv run python benchmarks/speed.py 10000

Every recorded call is written to disk before the program continues, so record is the slowest.
"""

import sys
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager

import replaydeck
from replaydeck.diff import diff_runs
from replaydeck.store import RunStore


@replaydeck.tool
def look_up(number: int) -> dict[str, object]:
    return {"number": number, "text": "some words " * 20}


@contextmanager
def timed(what: str) -> Iterator[None]:
    start = time.perf_counter()
    yield
    print(f"{what:8}{time.perf_counter() - start:6.2f} s")


def main(count: int) -> None:
    with tempfile.TemporaryDirectory() as root:
        with timed("record"), replaydeck.record("speed", root=root):
            for number in range(count):
                look_up(number)
        with timed("replay"), replaydeck.replay("speed", root=root):
            for number in range(count):
                look_up(number)
        with timed("load"):
            run = RunStore(root).load("speed")
        with timed("diff"):
            diff_runs(run, run)


if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 10_000)
