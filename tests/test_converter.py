import os
import signal
import sqlite3
import subprocess
import sys
import time

import pyarrow.parquet as pq
import pytest

import fake_game as game
from f1telemetry import converter
from f1telemetry import recorder as rec
from f1telemetry.columns import COLUMNS
from running import ROOT, wait_until
from test_recorder import Session, frames, meta, read

BOOLS = [name for name, kind in COLUMNS if kind == "bool"]


def record(folder, laps=1, **options):
    [(path, _)] = Session(folder).drive(game.drive(laps, **options)).close()
    return path


class Results:
    def __init__(self):
        self.saved, self.failed = [], []
        self.queue = converter.ConversionQueue(
            lambda path, rows, reason: self.saved.append((path, rows, reason)),
            lambda path, error: self.failed.append((path, error)))


def test_same_rows_out_as_in(tmp_path, monkeypatch):
    monkeypatch.setattr(converter, "BATCH", 1000)       # so it takes several batches
    db = record(tmp_path)
    before = read(db)
    for r in before:
        r.update({b: r[b] if r[b] is None else bool(r[b]) for b in BOOLS})
    after = pq.read_table(converter.convert(db)).to_pylist()
    assert len(after) == 149 * 22 and after == before


def test_saved_file_name_and_details(tmp_path):
    db = record(tmp_path, uid=2**64 - 1)
    details = meta(db)
    saved = converter.convert(db)
    assert saved.name == db.name.replace("recording_", "saved_").replace(".db", ".parquet")
    stored = pq.read_schema(saved).metadata
    for key in ("recordingId", "sessionUID", "startedAt"):
        assert stored[key.encode()].decode() == details[key]
    assert [f.name for f in tmp_path.iterdir()] == [saved.name]


def test_crashed_recording_is_converted_in_full(tmp_path):
    # Killed while recording: the newest rows are still in the write-ahead log.
    code = """
import sys, os; sys.path[:0] = ["tests", "."]
from pathlib import Path
import fake_game as game
from f1telemetry import recorder as rec
from test_recorder import frames
f = frames([game.moment(1, 1, 7)])[0]
file = rec.RecordingFile(Path(sys.argv[1]), f)
file.write([rec.row(f, 0, 1.0)] * 50)
os.kill(os.getpid(), 9)
"""
    subprocess.run([sys.executable, "-c", code, tmp_path], cwd=ROOT)
    [db] = tmp_path.glob("*.db")
    assert (tmp_path / f"{db.name}-wal").exists()
    assert pq.read_metadata(converter.convert(db)).num_rows == 50


def test_failed_conversion_keeps_the_db(tmp_path):
    db = record(tmp_path)
    with sqlite3.connect(db) as c:
        c.execute("update frames set speed = 'broken' where rowid = 3000")
    c.close()
    with pytest.raises(Exception):
        converter.convert(db)
    assert [f.name for f in tmp_path.iterdir()] == [db.name]


def test_new_file_is_on_the_disk_before_the_recording_is_deleted(tmp_path, monkeypatch):
    # Otherwise a power cut just after a save could lose both.
    db = record(tmp_path)
    steps = []
    really = converter.flush_to_disk

    def flush(path):
        steps.append((path.name, sorted(f.suffix for f in tmp_path.iterdir())))
        really(path)
    monkeypatch.setattr(converter, "flush_to_disk", flush)
    converter.convert(db)
    file, folder = steps
    assert file[0].endswith(".tmp") and ".db" in file[1] and ".parquet" not in file[1]
    assert folder[0] == tmp_path.name and ".db" in folder[1] and ".parquet" in folder[1]


def test_recording_with_no_rows_is_cleared_away(tmp_path):
    db = record(tmp_path)
    with sqlite3.connect(db) as c:
        c.execute("delete from frames")
    c.close()
    never_started = tmp_path / "recording_20260101_000000_000.db"
    never_started.touch()
    assert converter.convert(db) is None and converter.convert(never_started) is None
    assert list(tmp_path.iterdir()) == []


def test_queue_reports_saved_and_failed(tmp_path):
    good = record(tmp_path)
    bad = tmp_path / "recording_20260101_000000_000.db"
    bad.write_bytes(b"not a database" * 100)
    r = Results()
    r.queue.add(bad, "manual")
    r.queue.add(good, "manual")
    r.queue.wait()
    [(path, rows, reason)] = r.saved
    assert path.exists() and rows == 149 * 22 and reason == "manual"
    [(path, error)] = r.failed
    assert path == bad and "not a database" in error and bad.exists()


def test_recover_converts_leftovers(tmp_path):
    record(tmp_path)
    record(tmp_path)
    old, new = tmp_path / "saved_1.parquet.9.tmp", tmp_path / "saved_2.parquet.9.tmp"
    old.touch()
    new.touch()
    os.utime(old, (time.time() - 7200,) * 2)
    r = Results()
    r.queue.recover(tmp_path)
    r.queue.wait()
    assert [reason for _, _, reason in r.saved] == ["recovered"] * 2
    assert not list(tmp_path.glob("*.db"))
    assert not old.exists() and new.exists()


def start_recording(folder):
    [frame] = frames([game.moment(1, 1, 7)])
    file = rec.RecordingFile(folder, frame)
    file.write([rec.row(frame, 0, 1.0)] * 50)
    return file


def test_recover_leaves_a_recording_in_use_alone(tmp_path):
    file = start_recording(tmp_path)
    r = Results()
    r.queue.recover(tmp_path)
    r.queue.wait()
    assert r.saved == r.failed == [] and file.path.exists()
    file.close()
    r.queue.recover(tmp_path)
    r.queue.wait()
    assert [rows for _, rows, _ in r.saved] == [50]
    assert [f.suffix for f in tmp_path.iterdir()] == [".parquet"]


def test_recording_in_use_is_not_converted(tmp_path, monkeypatch):
    monkeypatch.setattr(converter, "WAIT_SECONDS", 0.3)
    file = start_recording(tmp_path)
    with pytest.raises(Exception, match="still using"):
        converter.convert(file.path)
    assert file.path.exists() and not list(tmp_path.glob("saved_*"))
    file.close()
    assert converter.convert(file.path)


def test_already_finished_by_another_copy_counts_as_saved(tmp_path):
    db = record(tmp_path)
    saved = converter.convert(db)
    assert not db.exists()
    r = Results()
    r.queue.add(db, "recovered")
    r.queue.wait()
    assert r.saved == [(saved, 149 * 22, "recovered")] and r.failed == []


def test_missing_recording_is_an_error(tmp_path):
    with pytest.raises(Exception):
        converter.convert(tmp_path / "recording_1.db")
    assert list(tmp_path.iterdir()) == []


def test_recover_with_no_folder_yet(tmp_path):
    r = Results()
    r.queue.recover(tmp_path / "logs")
    r.queue.wait()
    assert r.saved == r.failed == []


def test_interrupt_does_not_stop_conversion(tmp_path):
    db = record(tmp_path)
    code = """
import os, sys, time
from pathlib import Path
from f1telemetry.converter import ConversionQueue
ConversionQueue(lambda *a: None, lambda *a: None).add(Path(sys.argv[1]), "manual")
print("started", flush=True)
try: time.sleep(20)
except KeyboardInterrupt: os._exit(0)
"""
    # Ctrl-C goes to every process in the terminal's group, so do the same here.
    p = subprocess.Popen([sys.executable, "-c", code, db], cwd=ROOT, text=True,
                         stdout=subprocess.PIPE, start_new_session=True)
    assert p.stdout.readline() == "started\n"
    time.sleep(0.15)
    os.killpg(p.pid, signal.SIGINT)
    assert p.wait(10) == 0
    [saved] = wait_until(lambda: list(tmp_path.glob("saved_*.parquet")), 10, "the conversion")
    assert pq.read_metadata(saved).num_rows == 149 * 22
