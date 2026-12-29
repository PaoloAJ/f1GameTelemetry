import warnings

import pandas as pd
import pytest

import fake_game as game
from f1telemetry import packets
from f1telemetry.analysis import laps

WHEELS = ["RL", "RR", "FL", "FR"]


def player_rows(moments):
    """The player's decoded values, one row per moment."""
    rows, car = [], {}
    for n, moment in enumerate(moments):
        for data in moment:
            p = packets.decode(data)
            car.update(p.cars[0] if p.cars else p.player or {})
        locks = laps.compute_lockups(car["wheelSlipRatio"], car["brake"])
        rows.append({**car, "isPlayer": True, "sessionTime": n / 60,
                     **{f"lockup_{w}": v for w, v in zip(WHEELS, locks)}})
    return pd.DataFrame(rows)


@pytest.fixture(scope="module")
def driven():
    return player_rows(game.drive(3))


def test_lap_summary(driven):
    found = laps.lap_summaries(driven)
    assert [l["lap"] for l in found] == [1, 2, 3]
    assert [l["lapTimeMS"] for l in found] == [92000, 92000, None]
    assert [l["sector3MS"] for l in found] == [31000, 31000, None]
    assert [l["lockups"] for l in found] == [1, 1, 1]
    assert found[0]["maxSpeed"] == 299
    assert found[0]["frames"] == 150 and found[0]["invalid"] is False


def test_lap_traces_line_up_with_distance(driven):
    data = laps.lap_traces(driven, 2)
    assert len(data["dist"]) == len(data["speed"]) == len(data["lockup"]) == 150
    assert data["dist"][0] == 0 and data["dist"][-1] == pytest.approx(1043)
    [[start, end]] = data["lockupZones"]
    assert 420 < start < end < 480


def test_missing_lap_is_none(driven):
    assert laps.lap_traces(driven, 9) is None


def test_empty_lockup_cells_count_as_no_lockup(driven):
    rows = driven.copy()
    for w in WHEELS:
        rows[f"lockup_{w}"] = rows[f"lockup_{w}"].astype(object)
        rows.loc[:10, f"lockup_{w}"] = None
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert laps.lap_summaries(rows)[0]["lockups"] == 1


def test_input_is_not_changed(driven):
    before = list(driven.columns)
    laps.lap_summaries(driven)
    assert list(driven.columns) == before


def test_lockup_needs_brake_and_slip():
    assert laps.compute_lockups([-0.4, -0.1, -0.21, 0.3], brake=0.8) == [True, False, True, False]
    assert laps.compute_lockups([-0.4] * 4, brake=0.0) == [False] * 4
