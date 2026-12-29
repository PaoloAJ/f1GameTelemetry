"""Turns a finished recording_<time>.db into saved_<time>.parquet.

Runs as its own process, because converting inside the app makes it stutter:

    python -m f1telemetry.converter logs/recording_X.db
"""

import json
import os
import queue
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

from .columns import COLUMNS
from .in_use import InUse, Mark, is_in_use

PROJECT = Path(__file__).resolve().parent.parent
BATCH = 20_000              # rows in memory at once
STALE_TMP_SECONDS = 3600
WAIT_SECONDS = 60           # for another copy that is converting the same recording

_TYPES = {"int": pa.int64(), "float": pa.float64(), "bool": pa.bool_()}


def saved_path(db):
    return db.with_name(db.name.replace("recording_", "saved_", 1)).with_suffix(".parquet")


def convert(db):
    """Returns the finished file, or None if nothing was recorded. The .db is only
    removed once the new file is complete, and is left alone if anything fails."""
    mark = _claim(db)
    try:
        if not db.exists() and saved_path(db).exists():
            return saved_path(db)       # another copy got there first
        return _convert(db)
    finally:
        mark.remove()


def _claim(db):
    end = time.monotonic() + WAIT_SECONDS
    while True:
        try:
            return Mark(db)
        except InUse:
            if time.monotonic() >= end:
                raise
            time.sleep(0.1)


def _convert(db):
    source = sqlite3.connect(f"{db.resolve().as_uri()}?mode=rw", uri=True)
    try:
        rows = 0
        if source.execute("select 1 from sqlite_master where name = 'frames'").fetchone():
            [[rows]] = source.execute("select count(*) from frames")
        if rows:
            _write(source, rows, saved_path(db))
    finally:
        source.close()
    for suffix in ("", "-wal", "-shm"):
        db.with_name(db.name + suffix).unlink(missing_ok=True)
    return saved_path(db) if rows else None


def _write(source, expected, target):
    details = dict(source.execute("select key, value from meta"))
    schema = pa.schema([(name, _TYPES[kind]) for name, kind in COLUMNS], metadata=details)
    bools = [i for i, (_, kind) in enumerate(COLUMNS) if kind == "bool"]
    names = ", ".join(name for name, _ in COLUMNS)
    tmp = target.with_name(f"{target.name}.{os.getpid()}.tmp")
    try:
        with pq.ParquetWriter(tmp, schema) as out:
            cursor = source.execute(f"select {names} from frames order by rowid")
            while batch := cursor.fetchmany(BATCH):
                columns = list(zip(*batch))
                for i in bools:     # SQLite stores these as 0 and 1
                    columns[i] = [v if v is None else bool(v) for v in columns[i]]
                out.write_table(pa.table(
                    [pa.array(c, f.type) for c, f in zip(columns, schema)], schema=schema))
        written = pq.read_metadata(tmp).num_rows
        if written != expected:
            raise RuntimeError(f"wrote {written} of {expected} rows")
        flush_to_disk(tmp)
        os.replace(tmp, target)
        flush_to_disk(target.parent)    # the new name, before the .db is deleted
    finally:
        tmp.unlink(missing_ok=True)


def flush_to_disk(path):
    """Wait until a file, or a folder's list of files, would survive a power cut."""
    if path.is_dir() and os.name == "nt":
        return      # Windows cannot do this for a folder
    fd = os.open(path, os.O_RDONLY if path.is_dir() else os.O_RDWR)
    try:
        try:
            import fcntl
            fcntl.fcntl(fd, fcntl.F_FULLFSYNC)      # a Mac's fsync stops at the drive's cache
        except (ImportError, AttributeError, OSError):
            os.fsync(fd)
    finally:
        os.close(fd)


class ConversionQueue:
    """Converts recordings one at a time in the background.

    `on_saved` gets (file, rows, reason) and `on_failed` gets (file, error). Both
    are called on the queue's thread.
    """

    def __init__(self, on_saved, on_failed):
        self._on_saved = on_saved
        self._on_failed = on_failed
        self._queue = queue.Queue()
        threading.Thread(target=self._run, daemon=True, name="converter").start()

    def add(self, db, reason):
        self._queue.put((db, reason))

    def recover(self, folder):
        """Queue recordings left over from a crash. Call before recording starts.
        Another copy may be recording to the same folder; its file is not ours."""
        for tmp in folder.glob("saved_*.tmp"):
            if time.time() - tmp.stat().st_mtime > STALE_TMP_SECONDS:
                tmp.unlink(missing_ok=True)
        for db in sorted(folder.glob("recording_*.db")):
            if is_in_use(db):
                print(f"[log]   {db.name} is in use by another copy, leaving it alone")
            else:
                self.add(db, "recovered")

    def wait(self):
        """Return once everything queued so far is done."""
        self._queue.join()

    def _run(self):
        while True:
            db, reason = self._queue.get()
            try:
                self._convert(db, reason)
            except Exception as e:
                self._on_failed(db, str(e))
            finally:
                self._queue.task_done()

    def _convert(self, db, reason):
        # Its own session, so Ctrl-C in the terminal does not stop it half way.
        done = subprocess.run(
            [sys.executable, "-m", "f1telemetry.converter", str(db.resolve())],
            cwd=PROJECT, capture_output=True, text=True, start_new_session=True)
        if done.returncode:
            error = (done.stderr.strip().splitlines() or ["stopped early"])[-1]
            self._on_failed(db, error)
            return
        result = json.loads(done.stdout)
        if result["rows"]:
            self._on_saved(Path(result["file"]), result["rows"], reason)


def main():
    try:
        saved = convert(Path(sys.argv[1]))
        rows = pq.read_metadata(saved).num_rows if saved else 0
    except Exception as e:
        sys.exit(f"{type(e).__name__}: {e}")
    print(json.dumps({"file": saved and str(saved), "rows": rows}))


if __name__ == "__main__":
    main()
