import pytest

import fake_game as game
from f1telemetry.receiver import FrameBuilder, Receiver
from running import send, spare_ports, wait_until


class Collected:
    """A frame builder and everything it produced."""

    def __init__(self):
        self.frames = []
        self.builder = FrameBuilder(self.frames.append)
        self.clock = 0.0

    def feed(self, *packets):
        for p in packets:
            self.clock += 0.001
            self.builder.feed(p, self.clock)
        return self


@pytest.fixture
def got():
    return Collected()


def test_one_frame_per_moment(got):
    for moment in game.drive(1):
        got.feed(*moment)
    got.builder.flush()
    assert len(got.frames) == 150
    f = got.frames[60]
    assert (f.session_uid, f.frame_id, f.overall_frame_id, f.player_idx) == (1, 60, 60, 0)
    assert f.game_time == 1.0 and f.session["trackId"] == 5
    assert len(f.cars) == 22 and f.cars[3]["carPosition"] == 4
    assert f.arrival < got.frames[61].arrival


def test_row_uses_speed_from_its_own_frame(got):
    # The lap packet comes first, so the old way paired it with the previous speed.
    got.feed(game.packet(game.LAP, frame=1), game.packet(game.TELEMETRY, frame=1, speed=100),
             game.packet(game.LAP, frame=2), game.packet(game.TELEMETRY, frame=2, speed=300))
    got.builder.flush()
    assert [f.cars[0]["speed"] for f in got.frames] == [100, 300]


def test_missing_packet_keeps_last_value(got):
    got.feed(game.packet(game.STATUS, frame=1, fuelInTank=33.0), game.packet(game.LAP, frame=1),
             game.packet(game.LAP, frame=2))
    got.builder.flush()
    assert [f.cars[0]["fuelInTank"] for f in got.frames] == [33.0, 33.0]


def test_frame_without_a_lap_packet_is_not_reported(got):
    got.feed(game.packet(game.TELEMETRY, frame=1), game.packet(game.LAP, frame=2))
    got.builder.flush()
    assert [f.frame_id for f in got.frames] == [2]


def test_earlier_frames_do_not_change_later(got):
    got.feed(game.packet(game.LAP, frame=1), game.packet(game.TELEMETRY, frame=1, speed=100),
             game.packet(game.LAP, frame=2), game.packet(game.TELEMETRY, frame=2, speed=300))
    assert got.frames[0].cars[0]["speed"] == 100


@pytest.mark.parametrize("behind", [1, 30])
def test_late_packet_is_dropped_and_counted(got, behind):
    got.feed(game.packet(game.LAP, frame=100), game.packet(game.TELEMETRY, frame=100, speed=100),
             game.packet(game.TELEMETRY, frame=100 - behind, speed=1))
    got.builder.flush()
    assert got.builder.late_packets == 1
    assert [f.cars[0]["speed"] for f in got.frames] == [100]


def test_jump_back_of_31_is_accepted(got):
    got.feed(game.packet(game.LAP, frame=100), game.packet(game.LAP, frame=69))
    got.builder.flush()
    assert got.builder.late_packets == 0
    assert [f.frame_id for f in got.frames] == [100, 69]


def test_flashback_keeps_recording(got):
    # The frame number goes back, the overall number carries on.
    got.feed(game.packet(game.LAP, frame=500, overall=500),
             game.packet(game.LAP, frame=490, overall=501))
    got.builder.flush()
    assert [(f.frame_id, f.overall_frame_id) for f in got.frames] == [(500, 500), (490, 501)]


def test_new_session_does_not_inherit_old_values(got):
    got.feed(game.packet(game.STATUS, uid=1, frame=50), game.packet(game.SESSION, uid=1, frame=50),
             game.packet(game.LAP, uid=1, frame=50), game.packet(game.LAP, uid=2, frame=45))
    got.builder.flush()
    assert [f.session_uid for f in got.frames] == [1, 2]
    assert "fuelInTank" not in got.frames[1].cars[0] and got.frames[1].session == {}


def test_last_frame_arrives_after_flush(got):
    got.feed(game.packet(game.LAP, frame=1))
    assert got.frames == []
    got.builder.flush()
    got.builder.flush()
    assert len(got.frames) == 1


def test_lockups_use_brake_from_the_same_frame(got):
    slip = [-0.4, 0.0, 0.0, -0.4]
    got.feed(game.packet(game.LAP, frame=1), game.packet(game.MOTION_EX, frame=1, wheelSlipRatio=slip),
             game.packet(game.TELEMETRY, frame=1, brake=0.9))
    got.builder.flush()
    assert got.frames[0].cars[0]["lockups"] == [True, False, False, True]
    assert "lockups" not in got.frames[0].cars[1]


@pytest.mark.parametrize("size", [0, 10, 29, 400])
def test_truncated_packet_is_ignored(got, size):
    got.feed(game.packet(game.LAP, frame=1)[:size], game.packet(game.LAP, frame=2))
    got.builder.flush()
    assert [f.frame_id for f in got.frames] == [2]


def test_player_index_out_of_range_is_ignored(got):
    got.feed(game.packet(game.LAP, frame=1, player=255))
    got.builder.flush()
    assert got.frames == []


def test_wrong_udp_format_is_reported(got):
    got.feed(game.packet(game.LAP, frame=1, fmt=2024))
    got.builder.flush()
    assert got.frames == [] and got.builder.wrong_format == 2024
    got.feed(game.packet(game.LAP, frame=2))
    assert got.builder.wrong_format is None


def test_receiver_carries_on_after_an_unexpected_error(capsys):
    seen = []

    def on_frame(frame):
        seen.append(frame.frame_id)
        if frame.frame_id in (3, 4):
            raise ValueError("something we did not expect")
    port = spare_ports()[0]
    receiver = Receiver(FrameBuilder(on_frame), port)
    receiver.start()
    try:
        send(port, list(game.drive(1))[:10])
        wait_until(lambda: seen and seen[-1] == 9, 5, "the frames after the error")
    finally:
        receiver.stop()
    assert seen == list(range(10))
    # Said once, not for every frame.
    assert capsys.readouterr().err.count("ValueError: something we did not expect") == 1
