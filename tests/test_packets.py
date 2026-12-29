import pytest

import fake_game as game
from f1telemetry import packets


def car(data, idx=0):
    return packets.decode(data).cars[idx]


def test_header_is_29_bytes():
    assert packets.HEADER_SIZE == 29


def test_header_fields():
    h = packets.decode_header(game.packet(
        game.LAP, uid=2**64 - 1, time=12.5, frame=700, overall=900, player=4))
    assert h.packet_format == 2025 and h.packet_id == 2
    assert h.session_uid == 2**64 - 1 and h.session_time == 12.5
    assert (h.frame, h.overall_frame, h.player_idx) == (700, 900, 4)


def test_unused_packet_type_is_none():
    assert packets.decode(game.packet(3)) is None


@pytest.mark.parametrize("field, value", [("speed", 287), ("gear", -1)])
def test_player_values_come_back_unchanged(field, value):
    data = game.packet(game.TELEMETRY, player=7, **{field: value})
    assert car(data, 7)[field] == value


def test_brake_comes_back_unchanged():
    data = game.packet(game.TELEMETRY, brake=0.8)
    assert car(data)["brake"] == pytest.approx(0.8)


def test_each_car_gets_its_own_values():
    data = game.packet(game.TELEMETRY, cars={3: {"speed": 111}, 21: {"speed": 222}})
    assert car(data, 3)["speed"] == 111
    assert car(data, 21)["speed"] == 222


def test_sector_minutes_are_added():
    data = game.packet(game.LAP, sector1TimeMS=62345)
    assert car(data)["sector1TimeMS"] == 62345


def test_wheels_are_rl_rr_fl_fr():
    data = game.packet(game.TELEMETRY, brakeTemps=[1, 2, 3, 4])
    assert car(data)["brakeTemps"] == [1, 2, 3, 4]


def test_wheel_slip_is_read_from_motion_ex():
    data = game.packet(game.MOTION_EX, wheelSlipRatio=[-0.1, -0.2, -0.3, -0.4])
    assert packets.decode(data).player["wheelSlipRatio"] == [-0.1, -0.2, -0.3, -0.4]


def test_session_track_and_weather():
    data = game.packet(game.SESSION, trackId=11, weather=3, airTemperature=-2)
    session = packets.decode(data).session
    assert (session["trackId"], session["weather"], session["airTemperature"]) == (11, 3, -2)
