import signal

import pytest

import fake_game as game
from running import App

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
