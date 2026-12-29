import json
import shutil
import subprocess

import pytest

from running import ROOT


@pytest.fixture(scope="module")
def page():
    """What lap review shows after each step in review_page.js."""
    if not shutil.which("node"):
        pytest.skip("needs Node")
    done = subprocess.run(["node", "tests/review_page.js"], cwd=ROOT, text=True,
                          capture_output=True, timeout=20)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def test_picking_another_session_before_the_first_one_loads(page):
    shown = page["changedMind"]
    assert shown["session"] == "small" and shown["laps"] == 1 and shown["hint"] == "1 lap"


def test_clicking_another_lap_before_the_first_one_loads(page):
    shown = page["twoClicks"]
    assert shown["selected"] == [2] and shown["charted"] == 2


def test_lap_that_is_gone_does_not_keep_the_last_charts(page):
    shown = page["missingLap"]
    assert shown["selected"] == [3] and shown["charted"] is None and shown["errors"] == []
