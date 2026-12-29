import signal
import sqlite3
import statistics
import subprocess
import sys
import time

import pytest

import fake_game as game
from f1telemetry import recorder as rec
from f1telemetry.columns import COLUMNS
from f1telemetry.receiver import FrameBuilder
from running import ROOT, wait_until

# What was recorded before the switch to SQLite. None of these may disappear.
OLD_COLUMNS = """
carIndex isPlayer sessionTime currentLapNum lapDistance totalDistance carPosition
sector currentLapInvalid lastLapTimeMS currentLapTimeMS sector1TimeMS
sector2TimeMS pitStatus penalties speed throttle brake steer gear rpm drs
worldPositionX worldPositionZ yaw gForceLateral gForceLongitudinal frontBrakeBias
fuelInTank fuelRemainingLaps actualTyreCompound visualTyreCompound tyresAgeLaps
ersStoreEnergy ersDeployMode tyreSurfTemp_RL tyreSurfTemp_RR tyreSurfTemp_FL
tyreSurfTemp_FR tyreInnerTemp_RL tyreInnerTemp_RR tyreInnerTemp_FL tyreInnerTemp_FR
tyrePressure_RL tyrePressure_RR tyrePressure_FL tyrePressure_FR brakeTemp_RL
brakeTemp_RR brakeTemp_FL brakeTemp_FR wheelSpeed_RL wheelSpeed_RR wheelSpeed_FL
wheelSpeed_FR wheelSlip_RL wheelSlip_RR wheelSlip_FL wheelSlip_FR lockup_RL
lockup_RR lockup_FL lockup_FR trackId trackLength weather trackTemperature
airTemperature sessionType
""".split()


def frames(moments):
    out = []
    builder = FrameBuilder(out.append)
    for n, moment in enumerate(moments):
        for data in moment:
            builder.feed(data, n / 60)
    builder.flush()
    return out


class Session:
    """A recorder, with what it reported and the files it finished."""

    def __init__(self, folder, **options):
        self.folder, self.statuses, self.closed = folder, [], []
        self.recorder = rec.Recorder(
            folder, self.statuses.append,
            lambda path, reason: self.closed.append((path, reason)), **options)
        self.recorder.start()

    def drive(self, moments):
        for f in frames(moments):
            self.recorder.submit(f)
        return self

    def close(self):
        self.recorder.close()
        return self.closed

    @property
    def reasons(self):
        return [reason for _, reason in self.closed]


@pytest.fixture
def session(tmp_path):
    s = Session(tmp_path)
    yield s
    s.recorder.close()


def read(path, sql="select * from frames"):
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in db.execute(sql)]
    finally:
        db.close()


def meta(path):
    return {r["key"]: r["value"] for r in read(path, "select * from meta")}


def test_no_column_was_lost():
    names = [name for name, _ in COLUMNS]
    assert set(OLD_COLUMNS) <= set(names) and len(names) == len(set(names))
    assert set(names) - set(OLD_COLUMNS) == {"gameTime", "frameId", "overallFrameId"}


def test_records_all_cars_with_expected_values(session):
    [(path, reason)] = session.drive(game.drive(1)).close()
    assert reason == "shutdown" and path.name.startswith("recording_") and path.suffix == ".db"
    rows = read(path)
    assert list(rows[0]) == [name for name, _ in COLUMNS]
    assert {r["carIndex"] for r in rows} == set(range(22))
    row = next(r for r in rows if r["isPlayer"] and r["frameId"] == 65)
    assert row["speed"] == 265 and row["lapDistance"] == 455 and row["trackId"] == 5
    assert row["brakeTemp_RL"] == 400 and row["brakeTemp_FR"] == 403
    assert row["lockup_FL"] == 1 and row["wheelSlip_FL"] == -0.4
    assert row["gameTime"] == pytest.approx(65 / 60, abs=1e-6)
    # The clock starts when the car first moves, one frame in.
    assert row["sessionTime"] == pytest.approx(64 / 60, abs=0.001)


def test_ai_cars_have_empty_wheel_slip(session):
    [(path, _)] = session.drive(game.drive(1)).close()
    row = next(r for r in read(path) if r["carIndex"] == 5)
    assert row["wheelSlip_RL"] is None and row["lockup_RL"] is None and row["speed"] == 200


def test_file_describes_itself(session):
    [(path, _)] = session.drive(game.drive(1, uid=2**64 - 1)).close()
    m = meta(path)
    assert m["sessionUID"] == "18446744073709551615"
    assert len(m["recordingId"]) == 36 and m["startedAt"].startswith("20")


def test_car_that_moved_less_than_2_metres_is_skipped(session):
    [(path, _)] = session.drive(
        game.moment(n, 1, n * 0.5) for n in range(41)).close()
    distances = [r["totalDistance"] for r in read(path) if r["isPlayer"]]
    assert distances == [2 * n for n in range(1, 11)]


def test_garage_creates_no_file(session, tmp_path):
    session.drive(game.moment(n, 1, 0) for n in range(200)).close()
    assert session.closed == [] and list(tmp_path.iterdir()) == []


def test_new_session_id_starts_new_file(session):
    session.drive([*game.drive(1, uid=1), *game.drive(1, uid=2)]).close()
    assert session.reasons == ["session", "shutdown"]
    assert [meta(p)["sessionUID"] for p, _ in session.closed] == ["1", "2"]


def test_restart_with_same_session_id_starts_new_file(session):
    session.drive([*game.drive(3), *game.drive(1)]).close()
    assert session.reasons == ["restart", "shutdown"]


def test_flashback_does_not_start_new_file(session):
    session.drive([*game.drive(3), *(game.moment(380 + n, 3, 560 + n * 7, overall=450 + n)
                                     for n in range(50))]).close()
    assert session.reasons == ["shutdown"]


def test_ten_second_pause_does_not_split(tmp_path):
    # The limit is 600 seconds; here 0.6 stands in for it and 0.01 for the pause.
    s = Session(tmp_path, idle_seconds=0.6).drive(game.drive(1))
    time.sleep(0.01)
    s.drive(game.drive(1, first_frame=750)).close()
    assert s.reasons == ["shutdown"]
    assert rec.IDLE_SECONDS == 600


def test_idle_limit_closes(tmp_path):
    s = Session(tmp_path, idle_seconds=0.3).drive(game.drive(1))
    wait_until(lambda: s.closed, 5, "the idle recording to close")
    s.close()
    assert s.reasons == ["idle"]


def test_parked_car_still_counts_as_idle(tmp_path):
    s = Session(tmp_path, idle_seconds=0.3).drive(game.drive(1))
    for n in range(40):
        s.drive([game.moment(200 + n, 1, 1043)])
        time.sleep(0.02)
    s.close()
    assert s.reasons == ["idle"]


def test_save_closes_and_driving_on_starts_another(session):
    session.drive(game.drive(1))
    session.recorder.save()
    session.drive(game.moment(200 + n, 2, n * 7) for n in range(50)).close()
    assert session.reasons == ["manual", "shutdown"]


def test_save_with_nothing_recorded_does_nothing(session):
    session.recorder.save()
    assert session.close() == []


def test_status_follows_the_recording(session):
    [(path, _)] = session.drive(game.drive(1)).close()
    states = [s["state"] for s in session.statuses]
    assert states[0] == "recording" and states[-1] == "saving"
    assert session.statuses[-1]["file"] == path.name
    assert session.statuses[-1]["rows"] == len(read(path)) == 149 * 22


def test_reaches_disk_while_still_recording(session, tmp_path):
    session.drive(game.moment(n, 1, n * 7) for n in range(10))     # under 600 rows
    wait_until(lambda: session.statuses and session.statuses[-1]["rows"], 3, "rows on disk")
    [path] = tmp_path.glob("*.db")
    assert len(read(path)) == 9 * 22


KILLED = """
import sys, time
sys.path[:0] = ["tests", "."]
from pathlib import Path
import fake_game as game
from f1telemetry.receiver import FrameBuilder
from f1telemetry.recorder import Recorder
r = Recorder(Path(sys.argv[1]), lambda s: None, lambda p, why: None)
r.start()
builder = FrameBuilder(r.submit)
start = time.monotonic()
for n, moment in enumerate(game.drive(50)):
    for data in moment:
        builder.feed(data, time.monotonic())
    print(n, flush=True)
    time.sleep(max(0, start + n / 60 - time.monotonic()))
"""


def test_forced_kill_loses_about_a_second(tmp_path):
    p = subprocess.Popen([sys.executable, "-c", KILLED, tmp_path], cwd=ROOT,
                         stdout=subprocess.PIPE, text=True)
    sent = 0
    for line in p.stdout:
        sent = int(line)
        if sent >= 200:
            p.send_signal(signal.SIGKILL)
            break
    p.wait()
    [path] = tmp_path.glob("*.db")
    on_disk = read(path, "select max(overallFrameId) as last from frames")[0]["last"]
    assert sent - on_disk <= 90        # 1.5 seconds at 60 frames a second


def test_save_cost_stays_flat(tmp_path):
    [frame] = frames([game.moment(1, 1, 7)])
    file = rec.RecordingFile(tmp_path, frame)
    batch = [rec.row(frame, i % 22, 1.0) for i in range(600)]

    def cost_at(rows):
        while file.rows < rows:
            file.write(batch * 10)
        times = []
        for _ in range(21):
            start = time.perf_counter()
            file.write(batch)
            times.append(time.perf_counter() - start)
        return statistics.median(times)

    small, large = cost_at(20_000), cost_at(400_000)
    file.close()
    assert large < 3 * small, f"{small * 1000:.1f} ms at 20,000 rows, {large * 1000:.1f} ms at 400,000"


def test_folder_that_cannot_be_written_reports_failed(tmp_path):
    folder = tmp_path / "locked"
    folder.mkdir()
    folder.chmod(0o500)
    try:
        s = Session(folder).drive(game.drive(1))
        s.close()
    finally:
        folder.chmod(0o700)
    assert s.statuses[-1]["state"] == "failed" and s.statuses[-1]["message"]
    assert s.closed == []


def test_full_disk_keeps_the_file_and_recovers_next_session(session, tmp_path, monkeypatch):
    real, broken = rec.RecordingFile.write, []

    def write(self, rows):
        if self.rows > 600 and not broken:
            broken.append(self.path)
            raise sqlite3.OperationalError("database or disk is full")
        real(self, rows)
    monkeypatch.setattr(rec.RecordingFile, "write", write)

    session.drive([*game.drive(2, uid=1), *game.drive(1, uid=2)]).close()
    failed = [s for s in session.statuses if s["state"] == "failed"]
    assert "disk is full" in failed[0]["message"]
    assert broken[0].exists() and read(broken[0])
    [(path, _)] = session.closed
    assert meta(path)["sessionUID"] == "2"


def test_falling_behind_is_reported(tmp_path, monkeypatch):
    monkeypatch.setattr(rec, "QUEUE_LIMIT", 100)
    statuses = []
    r = rec.Recorder(tmp_path, statuses.append, lambda *_: None)
    for f in frames(game.drive(1)):     # not started yet, so nothing drains
        r.submit(f)
    r.start()
    r.close()
    assert "failed" in [s["state"] for s in statuses]
    assert statuses[-1]["message"] == "50 moments were not recorded, the computer could not keep up"
