import shutil
import sqlite3
import time

import pandas as pd
import pytest

import fake_game as game
from f1telemetry import converter, recordings
from f1telemetry import recorder as rec
from f1telemetry.analysis import laps
from test_converter import record
from test_recorder import OLD_COLUMNS, Session, frames


def test_running_recording_can_be_read(tmp_path):
    s = Session(tmp_path).drive(game.drive(2))
    try:
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            found = recordings.list_recordings(tmp_path)
            if found and s.statuses[-1]["rows"] == 299 * 22:
                break
            time.sleep(0.05)
        assert [f["saved"] for f in found] == [False]
        rows = recordings.load_player(recordings.resolve(found[0]["file"], tmp_path))
        assert len(rows) == 299 and laps.lap_summaries(rows)[0]["lapTimeMS"] == 92000
    finally:
        s.close()


def test_both_formats_load_the_same(tmp_path):
    db = record(tmp_path, laps=2)
    running = recordings.load_player(db)
    saved = recordings.load_player(converter.convert(db))
    assert list(running.columns) == list(saved.columns)
    pd.testing.assert_frame_equal(running, saved, check_dtype=False)
    assert laps.lap_summaries(running) == laps.lap_summaries(saved)


def test_name_still_works_after_conversion(tmp_path):
    db = record(tmp_path)
    saved = converter.convert(db)
    assert recordings.resolve(db.name, tmp_path) == saved
    # Converted in the moment between looking it up and opening it.
    assert len(recordings.load_player(db)) == 149


def test_recording_in_both_formats_is_listed_once(tmp_path):
    db = record(tmp_path)
    copy = tmp_path / "copy"
    shutil.copy(db, copy)
    saved = converter.convert(db)
    copy.rename(db)
    assert [f["file"] for f in recordings.list_recordings(tmp_path)] == [saved.name]


def test_newest_is_first_and_other_files_are_ignored(tmp_path):
    first = converter.convert(record(tmp_path))
    second = converter.convert(record(tmp_path))
    for name in ("notes.parquet", "saved_1.parquet.12.tmp", "uploads.db"):
        (tmp_path / name).touch()
    assert [f["file"] for f in recordings.list_recordings(tmp_path)] == [second.name, first.name]


def test_no_folder_yet_is_an_empty_list(tmp_path):
    assert recordings.list_recordings(tmp_path / "logs") == []


@pytest.mark.parametrize("name", ["saved_1.parquet", "session_1.parquet"])
def test_old_file_without_new_columns_loads(tmp_path, name):
    old = pd.read_parquet(converter.convert(record(tmp_path, laps=2)))[OLD_COLUMNS]
    old.to_parquet(tmp_path / name)
    rows = recordings.load_player(recordings.resolve(name, tmp_path))
    assert laps.lap_summaries(rows)[0]["lapTimeMS"] == 92000


def test_damaged_file_does_not_hide_the_others(tmp_path):
    good = converter.convert(record(tmp_path))
    names = ["saved_20260101_000000.parquet", "recording_20260102_000000.db"]
    for name in names:
        (tmp_path / name).write_bytes(b"damaged" * 100)
    assert {f["file"] for f in recordings.list_recordings(tmp_path)} == {good.name, *names}
    for name in names:
        with pytest.raises(recordings.UnreadableRecording):
            recordings.load_player(tmp_path / name)


@pytest.mark.parametrize("name", ["saved_9.parquet", "recording_9.db"])
def test_missing_file_says_so(tmp_path, name):
    with pytest.raises(FileNotFoundError):
        recordings.load_player(tmp_path / name)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("name", [
    "../x", "saved_1.parquet/../../x", "/etc/passwd", "saved_1.parquet\n", "uploads.db", ""])
def test_unsafe_names_are_refused(tmp_path, name):
    with pytest.raises(ValueError):
        recordings.resolve(name, tmp_path)


def test_only_player_rows_are_read(tmp_path):
    [frame] = frames([game.moment(1, 1, 7)])
    file = rec.RecordingFile(tmp_path, frame)
    file.write([rec.row(frame, i % 22, i / 1320) for i in range(400_000)])
    file.close()
    for path in (file.path, converter.convert(file.path)):
        start = time.perf_counter()
        rows = recordings.load_player(path)
        took = time.perf_counter() - start
        assert rows["isPlayer"].all() and len(rows) == 18182
        assert took < 2, f"{path.suffix} took {took:.1f} seconds"


def test_lap_review_loads_only_what_it_needs(tmp_path):
    db = record(tmp_path, laps=2)
    everything = recordings.load_player(db)
    for path in (db, converter.convert(db)):
        rows = recordings.load_player(path, laps.COLUMNS)
        assert set(rows.columns) == set(laps.COLUMNS)
        assert laps.lap_summaries(rows) == laps.lap_summaries(everything)
        assert laps.lap_traces(rows, 2) == laps.lap_traces(everything, 2)


def test_old_file_without_a_wanted_column_still_loads(tmp_path):
    old = pd.read_parquet(converter.convert(record(tmp_path, laps=2)))[OLD_COLUMNS]
    old.to_parquet(tmp_path / "saved_1.parquet")
    rows = recordings.load_player(tmp_path / "saved_1.parquet", laps.COLUMNS)
    assert "frameId" not in rows and len(laps.lap_summaries(rows)) == 2


def test_race_where_your_car_never_moved(tmp_path):
    # Only the other cars drove, for example after you retired.
    moments = [[game.packet(game.LAP, frame=n, cars={5: {"totalDistance": n * 7.0}})]
               for n in range(50)]
    [(db, _)] = Session(tmp_path).drive(moments).close()
    for path in (db, converter.convert(db)):
        rows = recordings.load_player(path, laps.COLUMNS)
        assert len(rows) == 0 and laps.lap_summaries(rows) == [] and laps.lap_traces(rows, 1) is None
