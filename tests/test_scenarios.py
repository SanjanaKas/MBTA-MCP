"""Replay every scenario against the recorded cassette and compare to snapshots.

Snapshots are the exact text the model would see, so a diff here is a visible change
to tool output. After an intentional change, re-record (scripts/record_fixtures.py)
or run with UPDATE_SNAPSHOTS=1 to rewrite them from the existing cassette.
"""

import os
from pathlib import Path

import pytest

from tests.scenarios import SCENARIOS

SNAPSHOTS = Path(__file__).parent / "snapshots"


@pytest.mark.parametrize("name", SCENARIOS)
async def test_scenario_matches_snapshot(service, name):
    method, kwargs = SCENARIOS[name]
    output = await getattr(service, method)(**kwargs) + "\n"
    snapshot = SNAPSHOTS / f"{name}.txt"
    if os.environ.get("UPDATE_SNAPSHOTS") or not snapshot.exists():
        snapshot.write_text(output)
    assert output == snapshot.read_text()
