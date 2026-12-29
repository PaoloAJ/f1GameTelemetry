import pytest

import server


@pytest.fixture(autouse=True)
def fresh():
    server.reset_sector_state()


def lap(number, last=0, s1=0, s2=0):
    server.update_sector3({"currentLapNum": number, "lastLapTimeMS": last,
                           "sector1TimeMS": s1, "sector2TimeMS": s2})


def test_sector3_is_lap_minus_s1_minus_s2():
    lap(1, s1=30000, s2=31000)
    lap(2, last=92000)
    assert server.state.data["lastLapSector3MS"] == 31000


def test_first_lap_is_all_purple_slower_lap_is_yellow():
    lap(1, s1=30000, s2=31000)
    lap(2, last=92000)
    assert server.state.data["lastLapSectorColors"] == ["purple"] * 3
    lap(2, last=92000, s1=30500, s2=30900)
    lap(3, last=93000)
    assert server.state.data["lastLapSectorColors"] == ["yellow", "purple", "yellow"]
