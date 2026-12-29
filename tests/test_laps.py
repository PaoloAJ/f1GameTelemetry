import pandas as pd
import pytest

import fake_game as game
import review_api
import server

WHEELS = ["RL", "RR", "FL", "FR"]


def player_rows(moments):
    """The player's decoded values, one row per moment."""
    rows, car = [], {}
    for n, packets in enumerate(moments):
        for data in packets:
            pid = server.decode_header(data)["packet_id"]
            if pid in server.PER_CAR_DECODERS:
                car.update(server.PER_CAR_DECODERS[pid](data, 0))
            elif pid == game.MOTION_EX:
                car.update(server.decode_motion_ex(data))
        locks = server.compute_lockups(car["wheelSlipRatio"], car["brake"])
        rows.append({**car, "isPlayer": True, "sessionTime": n / 60,
                     **{f"lockup_{w}": v for w, v in zip(WHEELS, locks)}})
    return pd.DataFrame(rows)


@pytest.fixture
def saved(tmp_path, monkeypatch):
    monkeypatch.setattr(review_api, "LOG_DIR", str(tmp_path))
    player_rows(game.drive(3)).to_parquet(tmp_path / "saved_1.parquet")
    return "saved_1.parquet"


def test_lap_summary(saved):
    laps = review_api.lap_summaries(saved)
    assert [l["lap"] for l in laps] == [1, 2, 3]
    assert [l["lapTimeMS"] for l in laps] == [92000, 92000, None]
    assert [l["sector3MS"] for l in laps] == [31000, 31000, None]
    assert [l["lockups"] for l in laps] == [1, 1, 1]
    assert laps[0]["maxSpeed"] == 299


def test_lap_traces_line_up_with_distance(saved):
    data = review_api.lap_data(saved, 2)
    assert len(data["dist"]) == len(data["speed"]) == len(data["lockup"]) == 150
    assert data["dist"][0] == 0 and data["dist"][-1] == pytest.approx(1043)
    [[start, end]] = data["lockupZones"]
    assert 420 < start < end < 480


def test_missing_lap_is_none(saved):
    assert review_api.lap_data(saved, 9) is None


def test_lockup_needs_brake_and_slip():
    assert server.compute_lockups([-0.4, -0.1, -0.21, 0.3], brake=0.8) == [True, False, True, False]
    assert server.compute_lockups([-0.4] * 4, brake=0.0) == [False] * 4
