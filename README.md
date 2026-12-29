# F1 25 Telemetry Dashboard

A live web dashboard, session recorder and lap review for EA SPORTS F1 25.
Python receives the game's UDP telemetry, shows it live in a browser, and records
every session so you can go back over it lap by lap.

```
F1 25 --UDP 20777--> server.py --+--> live dashboard (WebSocket 8765)
                                 +--> recording --> lap review and replay
```

The design and roadmap are in
[docs/design](docs/design/2026-12-29-architecture-and-roadmap.md).

## Install

Needs Python 3.10 or newer.

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

## Run

```bash
.venv/bin/python server.py
```

Then open <http://localhost:8000> in a browser.

If a copy is already running, the new one stops it, lets it save, and takes over. If
another program is using one of the ports, it tells you which one.

## Recording

Every run records all 22 cars. Use `LOG=0 .venv/bin/python server.py` for the
dashboard only.

A recording starts when a car moves, and ends when:

- a new session starts, or you restart the current one
- you press **Save Session** (driving on starts another)
- no car has moved for 10 minutes
- you stop the server

Pausing does not split a session. The dashboard shows `REC` while recording, and a
message in red if something goes wrong.

While you drive, rows go into `logs/recording_<time>.db` about once a second. When
the recording ends it becomes `logs/saved_<time>.parquet`. If the app crashes, you
lose about a second, and the rest is saved the next time you start the server. A power
cut can lose more.

If the dashboard says it could not finish a recording, the file stays in `logs/` and is
tried again at every start. If it keeps failing, move it out of `logs/`.

An hour-long race with 22 cars should need up to about 500 MB while recording and
250 MB once saved. This is an estimate. Saved sessions are never deleted automatically.

## Replay

Play a logged session back through the same dashboard:

```bash
.venv/bin/python replay.py                        # most recent session
.venv/bin/python replay.py logs/saved_X.parquet   # a specific file
```

Open <http://localhost:8000>; a control bar appears with play/pause, a seek
scrubber, and speed (0.25x–4x). Gauges, map, traces, and sector colors replay as they
appeared live. Rev lights, engine temperature and the gap ahead are not recorded.

## Lap review (saved-session analysis)

Open <http://localhost:8000/review.html> (linked from the dashboard header)
while the server is running to browse sessions lap by lap, including the one being
recorded:

- **Lap table** — time, S1/S2/S3 (session bests in purple), lockup count, max
  speed; incomplete laps shown dashed. Click a row to inspect that lap.
- **Speed chart** and **throttle/brake chart** vs lap distance, with **red
  shaded bands marking lockup zones** and a hover crosshair + tooltip
  (distance, speed, inputs, lockup flag).
- **Track map** — the lap's driven line with red markers at every lockup
  location, plus a zone/frame count.
- Deep-link a lap with `review.html?lap=N`.

Driving you undid with a flashback is left out.

## Capture and play back the game

Save the game's raw packets once, then use them for testing without driving again:

```bash
.venv/bin/python capture.py record                # drive, then press Ctrl-C
.venv/bin/python capture.py play captures/X.gz    # with server.py running
```

Stop `server.py` while recording a capture, because only one program can listen to the
game. Add `--speed 4` to play it back faster.

## Sector colors (purple / green / yellow)

When a lap completes, each sector is colored by the standard sim-racing
convention, both live and in replay:

- **purple** — fastest that sector has been all session
- **green** — a personal best for that sector (reserved; see note)
- **yellow** — slower than your best

> Note: in a single-driver session, the session-best and personal-best are the
> same reference, so sectors are purple (new best) or yellow (not). Green is
> wired in for future multi-reference use (e.g. comparing against an AI car).

## In-game setup

**Options → Settings → UDP Telemetry Settings**

| Setting        | Value                                   |
| -------------- | --------------------------------------- |
| UDP Telemetry  | On                                      |
| UDP IP Address | this machine's local IP (`ipconfig getifaddr en0`) |
| UDP Port       | 20777                                   |
| UDP Send Rate  | 20–60 Hz                                |
| UDP Format     | 2025                                    |

If the game runs on the same Mac as the server, the IP can be `127.0.0.1`.
Telemetry only flows while you're on track (Time Trial / Practice / a session) —
menus send nothing.

## Panels

- **Core driving** — gear, speed, RPM, rev-light strip, throttle/brake/steer, DRS, pit, lap-valid (CarTelemetry, packet 6)
- **Lap & timing** — current/last lap, sectors, position, lap number, gap ahead, lap progress (LapData, packet 2)
- **Tyres & temps** — per-wheel surface/inner temp + pressure, color-coded (CarTelemetry, packet 6)
- **Track map** — draws a live trail that grows as you drive (no full lap required), with a yaw-rotated car marker + g-force (Motion, packet 0)
- **Throttle · Brake** — the in-game telemetry trace: green throttle line and red brake line (each 0–100%), responsive to your pedals (CarTelemetry, packet 6)

## Files

| File | Purpose |
| --- | --- |
| `server.py`, `replay.py`, `capture.py` | the commands |
| `f1telemetry/packets.py` | raw packets to values |
| `f1telemetry/receiver.py` | receives packets and groups them into frames |
| `f1telemetry/recorder.py` | records to SQLite, and decides when a recording starts and ends |
| `f1telemetry/converter.py` | turns finished recordings into Parquet |
| `f1telemetry/in_use.py` | stops two copies from using the same recording |
| `f1telemetry/recordings.py` | lists and loads recordings |
| `f1telemetry/columns.py` | the list of recorded columns |
| `f1telemetry/analysis/` | lap times, sectors, lockups |
| `f1telemetry/live.py`, `web.py` | live feed, pages and lap review data |
| `f1telemetry/app.py`, `startup.py` | starting, connecting and stopping everything |
| `static/` | the dashboard and lap review pages |

## Tests

```bash
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest
.venv/bin/python tests/soak.py    # race-sized load test, about a minute
```

The tests use made-up packets. The app has not been tested against the real game yet.

## Ports

- `20777` UDP — telemetry in (match the game)
- `8765`  WebSocket — server → browser
- `8000`  HTTP — serves the dashboard
