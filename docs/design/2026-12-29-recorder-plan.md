# Stage 1 build plan: new recorder and code split

**Goal:** Recording cost stays flat for any session length, a crash loses about a
second at most, and the code is split so lap comparison has a clean home.

**How:** Split `server.py` into small modules first with no change in behaviour.
Then add a frame builder, a SQLite recorder and a separate converter process, and
point lap review and replay at one shared loader.

**Built with:** Python 3.10+, `sqlite3`, `websockets`, `pandas`, `pyarrow`, `pytest`.

**Design:** [2026-12-29-architecture-and-roadmap.md](2026-12-29-architecture-and-roadmap.md)

## Rules for every task

- Write the test, see it fail, write the code, see it pass, commit.
- Run `.venv/bin/pytest -q` before each commit. All of it must pass.
- `python3 server.py`, `python3 replay.py [file]` and `LOG=0` keep working.
- Ports stay 20777 (UDP), 8765 (WebSocket) and 8000 (web). Tests use other ports.
- The dashboard message keeps every current field name and stays at 30 per second.
- Every column recorded today keeps its name. Added: `gameTime`, `frameId`,
  `overallFrameId`.
- Old `saved_*.parquet` and `session_*.parquet` files must still open.
- Nothing in `packets.py` or `analysis/` touches the network or disk.
- Commit messages are lowercase and start with `(feat):`, `(fix):`, `(refactor):`,
  `(test):`, `(docs):` or `(chore):`.

## Easy to miss

The design implies these but does not spell them out. Each has a test in the task
shown.

1. The game is set to a different UDP format. Packets are ignored and the
   dashboard says why, instead of showing nonsense. (Task 4)
2. Lap review is open on a running session when it finishes and its filename
   changes. The page keeps working. (Task 6)
3. One damaged file in `logs/`. The other sessions still list and open. (Task 6)
4. A flashback goes back across the start line. The undone lap disappears and the
   redone lap has the right time. (Task 7)
5. Clicking through laps of a long race. Only your car's rows are read, so each
   click stays quick. (Task 6)

## Files

| File | Job |
|---|---|
| `server.py`, `replay.py`, `capture.py` | Commands only: read options, call the package |
| `f1telemetry/packets.py` | Bytes to values |
| `f1telemetry/receiver.py` | `Frame`, `FrameBuilder`, UDP thread |
| `f1telemetry/columns.py` | The one list of recorded columns and their types |
| `f1telemetry/recorder.py` | SQLite writing, when recordings start and end |
| `f1telemetry/converter.py` | SQLite to Parquet, and the queue that runs it |
| `f1telemetry/recordings.py` | List and load recordings in any format |
| `f1telemetry/live.py` | Current state and WebSocket feed |
| `f1telemetry/web.py` | Pages and lap review API |
| `f1telemetry/startup.py` | Port checks |
| `f1telemetry/app.py` | Connects the parts, handles shutdown |
| `f1telemetry/analysis/laps.py`, `sectors.py` | Lap times, lockups, colours |
| `tests/fake_game.py` | Builds made-up packets |

Removed at the end: `logger.py`, `review_api.py`, `main.py`.

---

## Task 1: Safety net around today's behaviour

**Files:** create `requirements.txt` (pandas, pyarrow, websockets),
`requirements-dev.txt` (pytest), `tests/fake_game.py`, `tests/test_packets.py`,
`tests/test_sectors.py`, `tests/test_laps.py`. Change `.gitignore`.

**Provides:**

```python
# tests/fake_game.py
def packet(pid: int, *, uid=1, time=0.0, frame=0, overall=None, player=0,
           fmt=2025, cars: dict[int, dict] | None = None, **player_values) -> bytes
def moment(frame: int, lap: int, dist: float, *, uid=1, time=None, overall=None,
           **player_values) -> list[bytes]     # one packet of each decoded type
def drive(laps: int, *, frames_per_lap=150, lap_ms=92000, uid=1,
          first_frame=0) -> Iterator[list[bytes]]
```

`drive` sets sector 1 to 30000 ms, sector 2 to 31000 ms, and locks all wheels for
one stretch of each lap. `overall` defaults to `frame`; `time` to `frame / 60`.

- [ ] Add `.venv/`, `.DS_Store`, `captures/` and `__pycache__/` to `.gitignore`, and
      run `git rm --cached .DS_Store` (the file stays on disk).
- [ ] Write `fake_game.py` and these tests against the current modules:

```python
def test_header_is_29_bytes(): assert server.HEADER_SIZE == 29
def test_decodes_player_speed_gear_and_brake()     # 287, -1, 0.8 come back unchanged
def test_sector_minutes_are_added()                # 1 min + 2345 ms == 62345
def test_wheels_are_rl_rr_fl_fr()                  # 1,2,3,4 in, same order out
def test_first_lap_is_all_purple_slower_lap_is_yellow()
def test_sector3_is_lap_minus_s1_minus_s2()        # 92000-30000-31000 == 31000
def test_lap_summary()  # 3 laps driven: laps 1 and 2 == 92000 ms, lap 3 time is None,
                        # lockups == 1 each
```

- [ ] Run `.venv/bin/pytest -q`. All pass, because this describes today's code.
- [ ] Commit: `(test): cover packet decoding, sectors and lap summaries`

## Task 2: Split out the pure parts

**Files:** create `f1telemetry/__init__.py`, `packets.py`, `analysis/__init__.py`,
`analysis/sectors.py`, `analysis/laps.py`. Change `server.py`, `review_api.py`,
`replay.py` and the tests' imports.

**Provides:**

```python
# packets.py
class Header(NamedTuple):
    packet_format: int; packet_id: int; session_uid: int; session_time: float
    frame: int; overall_frame: int; player_idx: int
class Packet(NamedTuple):
    header: Header
    cars: list[dict] | None      # 22 entries for per-car packets
    player: dict | None          # MotionEx only
    session: dict | None         # Session only
def decode_header(data: bytes) -> Header
def decode(data: bytes) -> Packet | None       # None: a type we do not use

# analysis/sectors.py
class SectorTracker:
    def update(self, car: dict) -> dict | None   # today's lastLapSector* fields
    def reset(self) -> None                      # when a lap completes, else None

# analysis/laps.py
LOCKUP_SLIP_THRESHOLD = -0.20
def compute_lockups(slip_ratio: list[float], brake: float) -> list[bool]
def lap_summaries(player: DataFrame) -> list[dict]      # same keys as /api/laps
def lap_traces(player: DataFrame, lap: int) -> dict | None   # same as /api/lapdata
```

- [ ] Point the Task 1 tests at the new names. They fail on import.
- [ ] Move the code. Bodies stay the same; `SectorTracker` replaces the module-level
      variables. Replace the deprecated `fillna(False)` in the lockup calculation
      with `== True`, which gives the same result without the pandas warning.
- [ ] Tests pass. Commit: `(refactor): split out packet decoding and lap analysis`

## Task 3: Split out the running parts, and fix startup and shutdown

**Files:** create `live.py`, `web.py`, `startup.py`, `app.py`, `tests/test_app.py`,
`tests/test_startup.py`. Reduce `server.py` to a command. Change `replay.py`.

**Provides:**

```python
# live.py
class LiveState:
    def update(self, car: dict, session: dict | None = None) -> None
    def set(self, **fields) -> None            # recording, savedNotice, replay...
    def snapshot(self) -> dict
class LiveFeed:
    def __init__(self, state, port: int, on_command: Callable[[dict], None])
    async def run(self) -> None

# web.py
def serve(port: int, log_dir: Path) -> ThreadingHTTPServer   # starts its own thread

# startup.py
class PortInUse(Exception): ...                # message names the program and port
def take_over(udp_port: int, tcp_ports: list[int], wait: float = 15.0) -> None

# app.py
async def run(udp_port, ws_port, http_port, log_dir, record=True) -> None
```

`server.py` accepts `--udp-port`, `--ws-port`, `--http-port` and `--log-dir`, with
today's values as defaults.

**`take_over` rules:** find TCP programs with `lsof -nP -t -iTCP:<port> -sTCP:LISTEN`
and UDP with `-iUDP:<port>`. A program is ours only if its command contains
`server.py` or `replay.py` **and** its working folder is this project
(`lsof -a -p <pid> -d cwd -Fn`). Ours gets a stop request, then a forced stop after
`wait` seconds. Anything else raises `PortInUse` and is left alone. If `lsof` is
missing, carry on as today.

- [ ] Write the tests:

```python
def test_drive_reaches_the_dashboard()         # speed, lap and sector 3 over WebSocket
def test_message_has_every_field_it_had_before()   # field list copied from today's State
def test_old_instance_is_replaced()
def test_connected_client_is_left_running()    # a client process on the port survives
def test_other_program_raises_and_survives()   # PortInUse, message has its name
def test_stop_request_runs_the_save()          # SIGTERM: a saved_* file exists after
```

- [ ] Run them. They fail, because `app.py` and `startup.py` do not exist yet.
- [ ] Move the code, and handle SIGTERM and Ctrl-C the same way in `app.run`.
- [ ] Tests pass. Commit: `(fix): stop closing browsers on startup and save on every exit`

## Task 4: Frame builder

**Files:** create `receiver.py`, `tests/test_frames.py`. Change `app.py`, `live.py`.

**Provides:**

```python
@dataclass
class Frame:
    session_uid: int; game_time: float; frame_id: int; overall_frame_id: int
    arrival: float               # time.monotonic() of its first packet
    player_idx: int
    cars: list[dict]             # copies, safe to pass between threads
    session: dict
class FrameBuilder:
    def __init__(self, on_frame: Callable[[Frame], None])
    def feed(self, data: bytes, arrival: float) -> None
    def flush(self) -> None
    late_packets: int; wrong_format: int | None    # the format number seen
class Receiver(threading.Thread):
    def __init__(self, builder: FrameBuilder, port: int)
    def stop(self) -> None
```

**Rules:**

- A packet with a new overall frame number finishes the current frame. `on_frame` is
  only called if that frame had a lap packet.
- 1 to 30 frames behind: drop it and add to `late_packets`. More than 30 behind:
  accept it as a new frame.
- A new session ID finishes the frame and clears all carried-over values.
- `Receiver` calls `flush()` after 0.25 seconds without packets, so the last frame is
  not lost.
- Lockups are worked out here, once the frame has both brake and wheel slip.
- `LiveState.apply(frame)` replaces packet-by-packet updates.

- [ ] Write the tests:

```python
def test_row_uses_speed_from_its_own_frame()   # lap packet arrives before telemetry
def test_missing_packet_keeps_last_value()
def test_packet_30_behind_is_dropped_and_counted()
def test_jump_back_of_31_is_accepted()
def test_new_session_does_not_inherit_old_values()
def test_last_frame_arrives_after_flush()
def test_truncated_packet_is_ignored()
def test_wrong_udp_format_is_reported()        # fmt=2024: no frames, wrong_format == 2024
```

- [ ] See them fail, write the code, see them pass.
- [ ] Show wrong format in the dashboard status text: `game is sending the 2024 format,
      set UDP Format to 2025`. The state field is `problem`. It clears when a 2025 packet
      arrives.
- [ ] Commit: `(feat): group packets into frames before using them`

## Task 5: SQLite recorder

**Files:** create `columns.py`, `recorder.py`, `tests/test_recorder.py`.

**Provides:**

```python
# columns.py
COLUMNS: list[tuple[str, str]]       # name, "int" | "float" | "bool"
def row(frame: Frame, car_idx: int, seconds: float) -> tuple

# recorder.py
class Recorder:
    def __init__(self, log_dir: Path, on_status: Callable[[dict], None],
                 on_closed: Callable[[Path, str], None],   # file, reason
                 idle_seconds: float = 600)
    def start(self) -> None
    def submit(self, frame: Frame) -> None     # never blocks
    def save(self) -> None                     # reason "manual"
    def close(self) -> None                    # reason "shutdown"; waits until closed
```

- File: `recording_<UTC time to the millisecond>.db`, write-ahead logging on,
  `synchronous=NORMAL`. Tables: `frames` (one column per `COLUMNS` entry) and
  `meta(key, value)` with `recordingId` (UUID), `sessionUID` (text) and `startedAt`.
- Save to disk every 1 second or 600 rows. Skip a car that moved less than 2 metres
  since its last row.
- Open a file only once a car has moved 2 metres, so sitting in the garage creates
  nothing.
- End on: a new session ID (`session`), game time falling from above 5 seconds to
  below 5 (`restart`), `save()`, `idle_seconds` without a new row (`idle`), `close()`.
- `on_status` gets `{"state", "file", "rows", "message"}`. State is `recording`,
  `saving`, `saved` or `failed`.
- The queue holds 3600 frames. If it is full, drop the frame and report `failed` with
  the number dropped. On a SQLite error, report `failed`, keep the file, and try again
  at the next session.

- [ ] Write the tests:

```python
def test_records_all_cars_with_expected_columns()
def test_large_session_id_survives()           # 2**64 - 1 comes back as text
def test_ai_cars_have_empty_wheel_slip()
def test_garage_creates_no_file()
def test_new_session_id_starts_new_file()
def test_restart_with_same_session_id_starts_new_file()
def test_flashback_does_not_start_new_file()   # game time 80 -> 65
def test_ten_second_pause_does_not_split()
def test_idle_limit_closes()                   # idle_seconds=0.3
def test_forced_kill_loses_about_a_second()    # SIGKILL a child process mid-drive;
                                               # rows on disk are within 1.5 s of sent
def test_save_cost_stays_flat()                # median save at 400,000 rows is under
                                               # 3x the median at 20,000
def test_disk_error_reports_failed_and_does_not_raise()
```

- [ ] See them fail, write the code, see them pass.
- [ ] Commit: `(feat): add sqlite recorder`

## Task 6: Converter and shared loader

**Files:** create `converter.py`, `recordings.py`, `tests/test_converter.py`,
`tests/test_recordings.py`.

**Provides:**

```python
# converter.py   (also: python -m f1telemetry.converter <file.db>, exit code 0 or 1)
def convert(db: Path) -> Path
class ConversionQueue:
    def __init__(self, on_saved: Callable[[Path, int, str], None],   # file, rows, reason
                 on_failed: Callable[[Path, str], None])             # file, error text
    def add(self, db: Path, reason: str) -> None
    def recover(self, log_dir: Path) -> None   # adds every leftover recording_*.db
    def wait(self) -> None

# recordings.py
def list_recordings(log_dir: Path) -> list[dict]     # same keys as /api/sessions
def resolve(name: str, log_dir: Path) -> Path        # ValueError if not a safe name
def load_player(path: Path) -> DataFrame             # UnreadableRecording if damaged
```

- `convert` reads 20,000 rows at a time, uses the types in `COLUMNS`, writes
  `saved_<time>.parquet.<pid>.tmp`, checks the row count, renames, then deletes the
  `.db`, `-wal` and `-shm` files. The three `meta` values go in the Parquet metadata.
- The queue runs one conversion at a time as a separate process, started with
  `start_new_session=True` so Ctrl-C does not reach it.
- `recover` also deletes `.tmp` files older than one hour.
- `resolve("recording_X.db")` returns `saved_X.parquet` once that exists. The list
  shows a recording once.
- `load_player` reads only the player's rows: a filter for Parquet, a `WHERE` for
  SQLite opened read-only.

- [ ] Write the tests:

```python
def test_same_rows_out_as_in()                 # values and empty cells match, all cars
def test_failed_conversion_keeps_the_db()      # and leaves no saved_* file
def test_recover_converts_leftovers()
def test_interrupt_does_not_stop_conversion()
def test_running_recording_can_be_read()
def test_name_still_works_after_conversion()
def test_old_file_without_new_columns_loads()
def test_damaged_file_does_not_hide_the_others()   # it still lists; opening it raises
                                               # UnreadableRecording
def test_unsafe_names_are_refused()            # "../x", "saved_1.parquet/../../x"
def test_only_player_rows_are_read()           # 400,000 rows, under 2 seconds
```

- [ ] See them fail, write the code, see them pass.
- [ ] Commit: `(feat): convert finished recordings to parquet`

## Task 7: Switch over

**Files:** change `app.py`, `web.py`, `replay.py`, `analysis/laps.py`,
`static/dashboard.js`, `static/index.html`. Delete `logger.py`, `review_api.py`.
Add to `tests/test_app.py` and `tests/test_laps.py`.

**Provides:** `drop_undone(player: DataFrame) -> DataFrame` in `analysis/laps.py`. Rows
are in the order they were recorded. Keep a row only if every later row has a higher
`frameId`. Return the input unchanged if `frameId` is missing or empty.
`lap_summaries` and `lap_traces` both call it first.

- [ ] Write the tests:

```python
def test_flashback_rows_are_dropped()
def test_flashback_across_the_start_line()     # one lap 2, with the redone lap's time
def test_drive_save_review_replay_agree()      # same sector times live, in /api/laps,
                                               # and in replay
def test_review_works_during_and_after_a_session()
def test_dashboard_keeps_running_when_recording_fails()
def test_leftover_recording_is_saved_on_next_start()
```

- [ ] See them fail. Connect recorder, queue and loader in `app.py`. Startup calls
      `recover`; shutdown closes the recording, then waits for the queue.
- [ ] The Save button calls `Recorder.save()`. `savedNotice` is sent once conversion
      finishes. Sector bests reset when a recording ends, as today.
- [ ] Dashboard: show `recording` state beside the connection status. `failed` stays on
      screen in red with its message.
- [ ] Lap review: `UnreadableRecording` returns status 422, and the page says the file
      cannot be read instead of keeping the previous session's laps on screen.
- [ ] Tests pass. Commit: `(feat): switch recording, review and replay to the new recorder`

## Task 8: Capture tool

**Files:** create `capture.py`, `f1telemetry/capture_file.py`, `tests/test_capture.py`.
Delete `main.py`.

**Provides:**

```python
def write_packets(path: Path, packets: Iterable[tuple[float, bytes]]) -> int
def read_packets(path: Path) -> Iterator[tuple[float, bytes]]
```

Gzip file. Each packet is `<dH` (seconds since start, length) followed by its bytes.
`capture.py record` writes `captures/capture_<time>.gz` and prints a running count by
packet type. `capture.py play <file> [--speed N] [--port N]` sends to `127.0.0.1`.

- [ ] Write the tests:

```python
def test_packets_come_back_unchanged()         # including types we do not decode
def test_cut_off_file_plays_up_to_the_cut()
def test_captured_drive_records_the_same_rows()   # direct and via capture; ignore
                                                  # sessionTime
```

- [ ] See them fail, write the code, see them pass.
- [ ] Commit: `(feat): add tool to capture and play back raw packets`

## Task 9: Prove it and update the docs

**Files:** change `README.md`; create `tests/soak.py` (run by hand, not by pytest).

- [ ] `soak.py` sends 22 cars at 60 frames a second for 60 seconds into a recording
      already holding 400,000 rows, with a dashboard connected. It prints the longest
      gap between dashboard updates and the rows lost.
- [ ] Run it. Pass: no gap over 100 ms, no rows lost, no late packets.
- [ ] Run the app, open the dashboard and lap review in a browser, and check a
      made-up drive end to end, including Save and a forced kill.
- [ ] README: virtual environment install, new file layout, new save rules, recovery,
      capture tool, running the tests. Remove the old logging section.
- [ ] Commit: `(docs): update readme for the new recorder`

Then the test drive (stage 2), using the capture tool from Task 8.
