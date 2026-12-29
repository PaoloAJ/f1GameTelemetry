import pytest

import fake_game as game
import server


def test_header_is_29_bytes():
    assert server.HEADER_SIZE == 29


@pytest.mark.parametrize("field, value", [("speed", 287), ("gear", -1)])
def test_player_values_come_back_unchanged(field, value):
    data = game.packet(game.TELEMETRY, player=7, **{field: value})
    assert server.decode_car_telemetry(data, 7)[field] == value


def test_brake_comes_back_unchanged():
    data = game.packet(game.TELEMETRY, brake=0.8)
    assert server.decode_car_telemetry(data, 0)["brake"] == pytest.approx(0.8)


def test_each_car_gets_its_own_values():
    data = game.packet(game.TELEMETRY, cars={3: {"speed": 111}, 21: {"speed": 222}})
    assert server.decode_car_telemetry(data, 3)["speed"] == 111
    assert server.decode_car_telemetry(data, 21)["speed"] == 222


def test_sector_minutes_are_added():
    data = game.packet(game.LAP, sector1TimeMS=62345)
    assert server.decode_lap_data(data, 0)["sector1TimeMS"] == 62345


def test_wheels_are_rl_rr_fl_fr():
    data = game.packet(game.TELEMETRY, brakeTemps=[1, 2, 3, 4])
    assert server.decode_car_telemetry(data, 0)["brakeTemps"] == [1, 2, 3, 4]


def test_wheel_slip_is_read_from_motion_ex():
    data = game.packet(game.MOTION_EX, wheelSlipRatio=[-0.1, -0.2, -0.3, -0.4])
    assert server.decode_motion_ex(data)["wheelSlipRatio"] == [-0.1, -0.2, -0.3, -0.4]


def test_session_track_and_weather():
    data = game.packet(game.SESSION, trackId=11, weather=3, airTemperature=-2)
    session = server.decode_session(data)
    assert (session["trackId"], session["weather"], session["airTemperature"]) == (11, 3, -2)
