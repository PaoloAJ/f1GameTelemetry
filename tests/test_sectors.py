from f1telemetry.analysis.sectors import SectorTracker


def lap(tracker, number, last=0, s1=0, s2=0):
    return tracker.update({"currentLapNum": number, "lastLapTimeMS": last,
                           "sector1TimeMS": s1, "sector2TimeMS": s2})


def test_sector3_is_lap_minus_s1_minus_s2():
    t = SectorTracker()
    assert lap(t, 1, s1=30000, s2=31000) is None
    done = lap(t, 2, last=92000)
    assert done["lastLapSector1MS"] == 30000
    assert done["lastLapSector2MS"] == 31000
    assert done["lastLapSector3MS"] == 31000


def test_first_lap_is_all_purple_slower_lap_is_yellow():
    t = SectorTracker()
    lap(t, 1, s1=30000, s2=31000)
    assert lap(t, 2, last=92000)["lastLapSectorColors"] == ["purple"] * 3
    lap(t, 2, last=92000, s1=30500, s2=30900)
    done = lap(t, 3, last=93000)
    assert done["lastLapSectorColors"] == ["yellow", "purple", "yellow"]
    assert done["sessionBestSectors"] == [30000, 30900, 31000]


def test_lap_without_sector_times_is_not_reported():
    t = SectorTracker()
    lap(t, 1)
    assert lap(t, 2, last=0) is None


def test_reset_forgets_the_best_sectors():
    t = SectorTracker()
    lap(t, 1, s1=30000, s2=31000)
    lap(t, 2, last=92000)
    t.reset()
    lap(t, 1, s1=35000, s2=36000)
    assert lap(t, 2, last=110000)["lastLapSectorColors"] == ["purple"] * 3
