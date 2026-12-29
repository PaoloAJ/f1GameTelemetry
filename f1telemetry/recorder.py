"""Records every car to a SQLite file while you drive.

One thread owns the file. Rows reach the disk about once a second, so a crash
loses very little, and a save takes the same time however long the session is.
"""

import queue
import sqlite3
import threading
import time
import traceback
import uuid
from datetime import datetime, timezone

from .columns import COLUMNS, row
from .in_use import InUse, Mark

SAVE_SECONDS = 1.0          # rows wait at most this long in memory
SAVE_ROWS = 600
MIN_MOVE = 2.0              # metres; a car that moved less is not recorded again
IDLE_SECONDS = 600.0        # no car moving for this long ends the recording
RESTART_SECONDS = 5.0       # the game clock dropping below this means a restart
QUEUE_LIMIT = 3600          # frames, about a minute

_SAVE, _CLOSE = object(), object()


class RecordingFile:
    """One recording_<time>.db file."""

    def __init__(self, folder, frame):
        folder.mkdir(parents=True, exist_ok=True)
        while True:
            now = datetime.now(timezone.utc)
            stamp = now.strftime("%Y%m%d_%H%M%S_%f")[:-3]
            self.path = folder / f"recording_{stamp}.db"
            try:
                self._mark = Mark(self.path)
            except InUse:
                pass
            else:
                if not self.path.exists():
                    break
                self._mark.remove()
            time.sleep(0.001)
        self.rows = 0
        try:
            self._create(frame, now)
        except BaseException:
            self._mark.remove()
            raise

    def _create(self, frame, now):
        self._db = sqlite3.connect(self.path)
        self._db.execute("pragma journal_mode = wal")
        self._db.execute("pragma synchronous = normal")
        kinds = {"int": "integer", "bool": "integer", "float": "real"}
        with self._db:
            self._db.execute("create table meta (key text primary key, value text)")
            self._db.executemany("insert into meta values (?, ?)", [
                ("recordingId", str(uuid.uuid4())),
                ("sessionUID", str(frame.session_uid)),     # too big for an integer
                ("startedAt", now.isoformat()),
            ])
            self._db.execute("create table frames (%s)" % ", ".join(
                f"{name} {kinds[kind]}" for name, kind in COLUMNS))
        self._insert = "insert into frames values (%s)" % ", ".join("?" * len(COLUMNS))

    def write(self, rows):
        with self._db:
            self._db.executemany(self._insert, rows)
        self.rows += len(rows)

    def close(self):
        try:
            self._db.close()
        finally:
            self._mark.remove()


class Recorder:
    """Decides when recordings start and end.

    `on_status` gets {state, file, rows, message}. `on_closed` gets each finished
    file and why it ended: session, restart, manual, idle or shutdown. Both are
    called on the recorder's thread.
    """

    def __init__(self, folder, on_status, on_closed, idle_seconds=IDLE_SECONDS):
        self._folder = folder
        self._on_status = on_status
        self._on_closed = on_closed
        self._idle_seconds = idle_seconds
        self._queue = queue.SimpleQueue()
        self._thread = threading.Thread(target=self._run, daemon=True, name="recorder")
        self.dropped = 0

        # Everything below is only touched by the recorder's thread.
        self._file = None
        self._error = None          # set when recording failed, until the next session
        self._dropped_before = 0
        self._previous = None
        self._distances = {}
        self._rows = []
        self._started = self._last_row = self._last_save = 0.0

    def start(self):
        self._thread.start()

    def submit(self, frame):
        """Queue a frame. Never waits; if we are far behind, the frame is lost and
        counted."""
        if self._queue.qsize() >= QUEUE_LIMIT:
            self.dropped += 1
        else:
            self._queue.put(frame)

    def save(self):
        """End the current recording. Driving on starts another."""
        self._queue.put(_SAVE)

    def close(self):
        """End the current recording and stop. Returns once it is safely on disk."""
        self._queue.put(_CLOSE)
        self._thread.join()

    # -- recorder thread ---------------------------------------------------

    def _run(self):
        item = None
        while item is not _CLOSE:
            try:
                item = self._queue.get(timeout=0.1)
            except queue.Empty:
                item = None
            try:
                if item is _SAVE:
                    self._end("manual")
                    self._error = None
                elif item is _CLOSE:
                    self._end("shutdown")
                elif item is not None:
                    self._take(item)
                self._tick()
            except Exception as e:      # a dead thread would lose laps silently
                if not isinstance(e, (sqlite3.Error, OSError)):
                    traceback.print_exc()
                self._fail(e)

    def _take(self, frame):
        before, self._previous = self._previous, frame
        if before is not None:
            if frame.session_uid != before.session_uid:
                self._new_session("session")
            elif frame.game_time < RESTART_SECONDS < before.game_time:
                self._new_session("restart")
        if self._error:
            return
        moved = [i for i, car in enumerate(frame.cars) if self._moved(i, car)]
        if not moved:
            return
        if self._file is None:
            self._file = RecordingFile(self._folder, frame)
            self._started, self._last_save = frame.arrival, time.monotonic()
            self._report("recording")
        self._rows += [row(frame, i, frame.arrival - self._started) for i in moved]
        self._last_row = time.monotonic()
        if len(self._rows) >= SAVE_ROWS:
            self._write()

    def _new_session(self, reason):
        self._end(reason)
        self._error = None
        self._distances.clear()

    def _moved(self, i, car):
        distance = car.get("totalDistance")
        if distance is None:
            return False
        last = self._distances.setdefault(i, distance)
        if abs(distance - last) < MIN_MOVE:
            return False
        self._distances[i] = distance
        return True

    def _tick(self):
        if self._file is None:
            return
        now = time.monotonic()
        if self._rows and now - self._last_save >= SAVE_SECONDS:
            self._write()
        if now - self._last_row >= self._idle_seconds:
            self._end("idle")

    def _write(self):
        self._file.write(self._rows)
        self._rows = []
        self._last_save = time.monotonic()
        self._report("failed" if self._lost() else "recording")

    def _end(self, reason):
        if self._file is None:
            return
        if self._rows:
            self._write()
        file = self._file
        file.close()
        self._report("saving")
        self._file, self._dropped_before = None, self.dropped
        self._on_closed(file.path, reason)

    def _fail(self, error):
        """Stop recording this session, but keep what is already on disk."""
        self._error = f"recording stopped: {error}"
        self._report("failed")
        file, self._file, self._rows = self._file, None, []
        if file is not None:
            try:
                file.close()
            except sqlite3.Error:
                pass

    def _lost(self):
        lost = self.dropped - self._dropped_before
        return lost and f"{lost} moments were not recorded, the computer could not keep up"

    def _report(self, state):
        self._on_status({
            "state": state,
            "file": self._file and self._file.path.name,
            "rows": self._file.rows if self._file else 0,
            "message": self._error or self._lost() or None,
        })
