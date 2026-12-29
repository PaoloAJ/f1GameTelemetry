import gzip
import signal
import subprocess
import sys

import pandas as pd
import pytest

import fake_game as game
from f1telemetry import capture_file
from running import ROOT, App, send, spare_ports, wait_until

UNUSED_TYPE = 4


def command(*args):
    return subprocess.Popen([sys.executable, "-u", "capture.py", *map(str, args)], cwd=ROOT,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)


def capture(folder, moments):
    """Record a drive with the real command, and return the file."""
    port = spare_ports()[0]
    p = command("record", "--port", port, "--out-dir", folder)
    assert "listening" in p.stdout.readline()
    send(port, moments)
    p.send_signal(signal.SIGINT)
    out, _ = p.communicate(timeout=10)
    assert p.returncode == 0, out
    [file] = folder.glob("capture_*.gz")
    return file, out


def test_packets_come_back_unchanged(tmp_path):
    packets = [(n / 60, data) for n, m in enumerate(game.drive(1)) for data in m]
    packets.append((2.5, game.packet(UNUSED_TYPE)))
    path = tmp_path / "capture_1.gz"
    assert capture_file.write_packets(path, packets) == len(packets) == 901
    assert list(capture_file.read_packets(path)) == packets


@pytest.mark.parametrize("keep", [0.5, 0.9, 0.999])
def test_cut_off_file_plays_up_to_the_cut(tmp_path, keep):
    packets = [(n / 60, data) for n, m in enumerate(game.drive(1)) for data in m]
    path = tmp_path / "capture_1.gz"
    capture_file.write_packets(path, packets)
    path.write_bytes(path.read_bytes()[:int(path.stat().st_size * keep)])
    got = list(capture_file.read_packets(path))
    assert 0 < len(got) < len(packets) and got == packets[:len(got)]


def test_cut_off_between_packets_loses_only_the_last(tmp_path):
    path = tmp_path / "capture_1.gz"
    capture_file.write_packets(path, [(0.0, b"abc"), (0.1, b"defg")])
    whole = gzip.decompress(path.read_bytes())
    path.write_bytes(gzip.compress(whole[:-1]))
    assert list(capture_file.read_packets(path)) == [(0.0, b"abc")]


def test_other_files_are_refused(tmp_path):
    path = tmp_path / "notes.txt"
    path.write_text("not a capture")
    p = command("play", path)
    out, _ = p.communicate(timeout=10)
    assert p.returncode == 1 and "not a capture file" in out and "Traceback" not in out


def test_record_saves_every_type_and_counts_them(tmp_path):
    moments = [*game.drive(1), [game.packet(UNUSED_TYPE)]]
    file, out = capture(tmp_path, moments)
    assert [data for _, data in capture_file.read_packets(file)] == [d for m in moments for d in m]
    assert "901 packets" in out and "Participants 1" in out and "LapData 150" in out


def test_record_warns_about_the_wrong_format_and_still_saves(tmp_path):
    file, out = capture(tmp_path, [[game.packet(game.LAP, fmt=2024)]] * 5)
    assert out.count("game is sending the 2024 format, set UDP Format to 2025") == 1
    assert len(list(capture_file.read_packets(file))) == 5


def test_record_does_not_warn_about_the_right_format(tmp_path):
    _, out = capture(tmp_path, game.drive(1))
    assert "format" not in out


def test_record_survives_a_forced_kill(tmp_path):
    port = spare_ports()[0]
    p = command("record", "--port", port, "--out-dir", tmp_path)
    p.stdout.readline()
    send(port, game.drive(1), pause=0.01)       # 1.5 seconds
    p.kill()
    p.wait()
    [file] = tmp_path.glob("capture_*.gz")
    assert len(list(capture_file.read_packets(file))) > 200


def test_busy_port_is_explained(tmp_path):
    with App(tmp_path) as app:
        p = command("record", "--port", app.udp, "--out-dir", tmp_path / "captures")
        out, _ = p.communicate(timeout=10)
        assert p.returncode == 1 and "stop server.py first" in out
        assert app.process.poll() is None


def saved_rows(folder, feed):
    with App(folder) as app:
        feed(app.udp)
        app.talk(until=lambda m: m["totalDistance"] == 3143)
        notice = app.talk({"cmd": "save"}, until=lambda m: m["savedNotice"])["savedNotice"]
    return pd.read_parquet(folder / notice["file"]).drop(columns="sessionTime")


def test_captured_drive_records_the_same_rows(tmp_path):
    folders = [tmp_path / n for n in ("captures", "direct", "played")]
    for f in folders:
        f.mkdir()
    file, _ = capture(folders[0], game.drive(3))

    def play(port):
        p = command("play", file, "--port", port)
        out, _ = p.communicate(timeout=20)
        assert p.returncode == 0 and "2,700 packets" in out, out

    direct = saved_rows(folders[1], lambda port: send(port, game.drive(3)))
    played = saved_rows(folders[2], play)
    pd.testing.assert_frame_equal(direct, played)


def test_play_keeps_the_original_pace(tmp_path):
    path = tmp_path / "capture_1.gz"
    capture_file.write_packets(path, [(0.0, b"a"), (1.0, b"b")])
    for speed, least, most in ((1, 0.9, 1.0), (4, 0.2, 0.25)):
        waits = []
        capture_file.play(path, lambda data: None, speed, sleep=waits.append)
        assert least <= sum(waits) <= most
