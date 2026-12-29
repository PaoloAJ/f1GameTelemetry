import signal
import time
import urllib.error

import pytest

import fake_game as game
from f1telemetry import app as core
from f1telemetry import recorder as rec
from running import App, wait_until
from test_converter import record
from test_recorder import frames

# Every field the dashboard was sent before the code was split up.
FIELDS = set("""
speed throttle steer brake gear rpm drs revLightsPercent brakeTemps
tyreSurfaceTemps tyreInnerTemps tyrePressures engineTemp lastLapTimeMS
currentLapTimeMS sector1TimeMS sector2TimeMS lastLapSector1MS lastLapSector2MS
lastLapSector3MS lastLapSectorColors sessionBestSectors savedNotice
deltaToCarInFrontMS deltaToRaceLeaderMS lapDistance totalDistance carPosition
currentLapNum pitStatus sector currentLapInvalid penalties worldPositionX
worldPositionZ yaw gForceLateral gForceLongitudinal wheelSpeed wheelSlipRatio
lockups frontBrakeBias fuelInTank fuelRemainingLaps actualTyreCompound
visualTyreCompound tyresAgeLaps ersStoreEnergy ersDeployMode connected
weather trackTemperature airTemperature totalLaps trackLength sessionType
trackId formula
""".split())


@pytest.fixture(scope="module")
def driven(tmp_path_factory):
    """The app after a three-lap drive."""
    with App(tmp_path_factory.mktemp("logs")) as app:
        app.send(game.drive(3))
        yield app


def test_drive_reaches_the_dashboard(driven):
    m = driven.talk(until=lambda m: m["totalDistance"] == 3143)
    assert m["currentLapNum"] == 3 and m["speed"] == 249 and m["connected"] is True
    assert m["lastLapSector3MS"] == 31000
    assert m["lastLapSectorColors"] == ["yellow"] * 3
    assert m["trackId"] == 5


def test_message_has_every_field_it_had_before(driven):
    assert FIELDS <= set(driven.talk())


def test_pages_are_served(driven):
    assert "TELEMETRY" in driven.get("/index.html")
    assert "lapTable" in driven.get("/review.html")


def test_save_button_then_lap_review(tmp_path):
    with App(tmp_path) as app:
        app.send(game.drive(3))
        notice = app.talk({"cmd": "save"}, until=lambda m: m["savedNotice"])["savedNotice"]
        assert notice["reason"] == "manual" and notice["rows"] > 9000
        assert notice["file"] in [s["file"] for s in app.get("/api/sessions")]
        laps = app.get(f"/api/laps?file={notice['file']}")
        assert [l["lapTimeMS"] for l in laps] == [92000, 92000, None]
        assert len(app.get(f"/api/lapdata?file={notice['file']}&lap=2")["dist"]) == 150


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGINT])
def test_every_kind_of_stop_saves(tmp_path, sig):
    app = App(tmp_path).wait_ready()
    app.send(game.drive(1))
    app.talk(until=lambda m: m["totalDistance"] > 1000)
    app.stop(sig)
    assert len(list(tmp_path.glob("saved_*.parquet"))) == 1, app.output()


def test_log_0_records_nothing(tmp_path):
    app = App(tmp_path, env={"LOG": "0"}).wait_ready()
    app.send(game.drive(1))
    app.stop()
    assert not list(tmp_path.glob("*.parquet"))


def test_replay_shows_the_saved_session(tmp_path):
    with App(tmp_path) as app:
        app.send(game.drive(3))
        file = app.talk({"cmd": "save"}, until=lambda m: m["savedNotice"])["savedNotice"]["file"]
    with App(tmp_path, script="replay.py", args=[tmp_path / file]) as replay:
        m = replay.talk({"cmd": "pause"}, {"cmd": "seek", "value": 0.5},
                        until=lambda m: m["replay"] and m["replay"]["index"] > 100)
        assert m["currentLapNum"] == 2 and m["replay"]["playing"] is False
        assert m["brakeTemps"] == [400, 401, 402, 403]
        m = replay.talk({"cmd": "speed", "value": 4}, {"cmd": "play"},
                        until=lambda m: m["currentLapNum"] == 3)
        assert m["lastLapTimeMS"] == 92000


def test_wrong_udp_format_is_explained_until_fixed(tmp_path):
    with App(tmp_path) as app:
        app.send([[game.packet(game.LAP, fmt=2024)]])
        m = app.talk(until=lambda m: m["problem"])
        assert m["problem"] == "game is sending the 2024 format, set UDP Format to 2025"
        app.send(game.drive(1))
        assert app.talk(until=lambda m: not m["problem"])["connected"] is True


def sectors(lap):
    return [lap["sector1MS"], lap["sector2MS"], lap["sector3MS"]]


def test_drive_save_review_replay_agree(tmp_path):
    with App(tmp_path) as app:
        app.send(game.drive(3))
        live = app.talk(until=lambda m: m["totalDistance"] == 3143)
        file = app.talk({"cmd": "save"}, until=lambda m: m["savedNotice"])["savedNotice"]["file"]
        reviewed = app.get(f"/api/laps?file={file}")
    with App(tmp_path, script="replay.py", args=[tmp_path / file]) as app:
        app.talk({"cmd": "speed", "value": 4})
        replayed = app.talk(until=lambda m: m["totalDistance"] == 3143)
    for shown in (live, replayed):
        assert [shown[f"lastLapSector{n}MS"] for n in (1, 2, 3)] == sectors(reviewed[1])
        assert shown["lastLapTimeMS"] == reviewed[1]["lapTimeMS"] == 92000


def test_review_works_during_and_after_a_session(tmp_path):
    with App(tmp_path) as app:
        app.send(game.drive(3))
        app.talk(until=lambda m: m["recording"] and m["recording"]["rows"] == 449 * 22)
        [running] = app.get("/api/sessions")
        assert running["file"].startswith("recording_") and running["saved"] is False
        during = app.get(f"/api/laps?file={running['file']}")

        app.talk({"cmd": "save"}, until=lambda m: m["savedNotice"])
        [saved] = app.get("/api/sessions")
        assert saved["file"].startswith("saved_") and saved["saved"] is True
        # The page still has the old name open.
        assert app.get(f"/api/laps?file={running['file']}") == during
        assert [l["lapTimeMS"] for l in during] == [92000, 92000, None]


def test_recording_status_is_shown(tmp_path):
    with App(tmp_path) as app:
        assert app.talk()["recording"] is None
        app.send(game.drive(1))
        m = app.talk(until=lambda m: m["recording"] and m["recording"]["rows"] == 149 * 22)
        assert m["recording"]["state"] == "recording" and m["recording"]["message"] is None
        m = app.talk({"cmd": "save"}, until=lambda m: m["recording"]["state"] == "saved")
        assert m["savedNotice"]["file"] == m["recording"]["file"]


def test_best_sectors_start_fresh_after_a_save(tmp_path):
    with App(tmp_path) as app:
        app.send(game.drive(2))
        app.talk({"cmd": "save"}, until=lambda m: m["savedNotice"])
        app.send(game.drive(2, uid=2))
        m = app.talk(until=lambda m: m["totalDistance"] == 2093)
        assert m["lastLapSectorColors"] == ["purple"] * 3


def test_dashboard_keeps_running_when_recording_fails(tmp_path):
    locked = tmp_path / "locked"
    locked.mkdir()
    locked.chmod(0o500)
    try:
        with App(tmp_path, args=["--log-dir", locked]) as app:
            app.send(game.drive(1))
            m = app.talk(until=lambda m: m["recording"])
            assert m["recording"]["state"] == "failed" and m["recording"]["message"]
            app.send(game.drive(2, first_frame=200))
            assert app.talk(until=lambda m: m["currentLapNum"] == 2)["connected"] is True
    finally:
        locked.chmod(0o700)


def test_dashboard_error_does_not_stop_recording(tmp_path, monkeypatch):
    app = core.App(tmp_path, record=True)

    def broken(frame):
        raise ValueError("cannot show this")
    monkeypatch.setattr(app.state, "apply", broken)
    app.start()
    for frame in frames(game.drive(1)):
        with pytest.raises(ValueError):
            app.on_frame(frame)
    app.recorder.close()
    app.conversions.wait()
    assert app.state.snapshot()["savedNotice"]["rows"] == 149 * 22


def test_leftover_recording_is_saved_on_next_start(tmp_path):
    left = record(tmp_path)
    with App(tmp_path) as app:
        notice = app.talk(until=lambda m: m["savedNotice"])["savedNotice"]
        assert notice["reason"] == "recovered" and notice["rows"] == 149 * 22
        assert not left.exists()


def test_old_damaged_recording_does_not_hide_the_new_one(tmp_path):
    (tmp_path / "recording_1.db").write_bytes(b"not a database" * 100)
    with App(tmp_path) as app:
        m = app.talk(until=lambda m: m["unfinished"])
        assert "recording_1.db" in m["unfinished"] and m["recording"] is None
        app.send(game.drive(1))
        m = app.talk(until=lambda m: m["recording"] and m["recording"]["rows"] == 149 * 22)
        assert m["recording"]["state"] == "recording" and m["recording"]["message"] is None
        m = app.talk({"cmd": "save"}, until=lambda m: m["recording"]["state"] == "saved")
        assert m["recording"]["message"] is None and "recording_1.db" in m["unfinished"]


def test_second_copy_leaves_the_first_ones_recording_alone(tmp_path):
    drive = list(game.drive(3))
    with App(tmp_path) as first:
        first.send(drive[:200])
        first.talk(until=lambda m: m["recording"] and m["recording"]["rows"] == 199 * 22)
        with App(tmp_path) as second:       # on other ports, so nothing stops the first
            time.sleep(1)
            assert second.talk()["savedNotice"] is None
            first.send(drive[200:])
            first.talk(until=lambda m: m["recording"]["rows"] == 449 * 22)
            notice = first.talk({"cmd": "save"}, until=lambda m: m["savedNotice"])["savedNotice"]
    assert notice["rows"] == 449 * 22


def test_damaged_file_gets_a_clear_answer(tmp_path):
    (tmp_path / "saved_1.parquet").write_bytes(b"damaged" * 100)
    with App(tmp_path) as app:
        with pytest.raises(urllib.error.HTTPError) as e:
            app.get("/api/laps?file=saved_1.parquet")
        assert e.value.code == 422
        with pytest.raises(urllib.error.HTTPError) as e:
            app.get("/api/laps?file=saved_2.parquet")
        assert e.value.code == 404


def test_second_ctrl_c_does_not_wait_for_a_long_save(tmp_path):
    [frame] = frames([game.moment(1, 1, 7)])
    file = rec.RecordingFile(tmp_path, frame)
    file.write([rec.row(frame, i % 22, i / 1320) for i in range(400_000)])
    file.close()
    app = App(tmp_path).wait_ready()
    app.process.send_signal(signal.SIGINT)
    wait_until(lambda: "again" in app.output(), 5, "the offer to skip")
    start = time.monotonic()
    app.stop(signal.SIGINT)
    assert time.monotonic() - start < 1.5
    # The conversion is its own process, so it still finishes.
    wait_until(lambda: list(tmp_path.glob("saved_*.parquet")), 15, "the conversion")
