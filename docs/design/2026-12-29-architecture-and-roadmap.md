# Architecture and roadmap

Status: approved
Date: 2026-12-29

Part 1 is the order of work. Part 2 is the full design for the first two stages.
Stages 3 to 6 are outlined only. Each gets its own short design before it is
built, because what we learn from real game data will change them.

## Why

The goal has not changed: record what the car does, find where time is lost, and
get faster. The live dashboard, recording, replay and lap review exist, but:

- Nothing has been tested against the real game, only made-up packets.
- Recording slows down as a session grows, and it blocks incoming game data
  while it saves.
- One file (`server.py`) does the receiving, decoding, state, sector colours,
  live feed, web serving and startup cleanup, so lap comparison has no clean
  place to go.

## Goals

- Recording cost stays flat however long the session is.
- If the app crashes, at most about one second of driving is lost.
- Lap review and replay keep working, including with files already saved.
- Lap times, sectors and lockups are calculated in one place and used everywhere.
- Each stage is useful by itself.

## Not goals

- WebRTC or live viewing from outside the home network.
- A new look for the dashboard, or a front-end framework.
- Supporting other games or older F1 titles.

What would make this a failure: a tidy new structure that never gets driven
with, or a recorder that loses laps without saying so.

---

# Part 1: Roadmap

| # | Stage | Finished when |
|---|---|---|
| 0 | Commit the work already on disk | Save button, lap review and docs are on GitHub |
| 1 | New recorder and code split | A race-sized session of made-up packets records with no slowdown, and a forced kill loses about a second at most |
| 2 | Real-game test | A real drive is captured, and every question in the stage 2 table has an answer |
| 3 | Lap comparison | Pick two laps and see where on track the time was lost |
| 4 | Upload and accounts | Finished sessions reach the server by themselves, even after an outage |
| 5 | Corner analysis | Every corner has a brake point, minimum speed, throttle point and time lost |
| 6 | ML weak-point ranking | It ranks corners better than simply sorting by time lost |

**Stage 3, lap comparison.** Line two laps up by distance and show the running
time difference under the speed and pedal charts. The reference can be your best
lap, an AI car's lap, or a theoretical best built from the best sectors.

**Stage 4, upload and accounts.** `DEPLOYMENT.md` is the starting point. Where it
differs from this document, this document wins.

- Finished sessions go into a small local queue (`logs/uploads.db`). It retries
  with growing gaps, from 30 seconds up to an hour, and survives restarts.
- Every recording has a permanent ID, so sending it twice never creates a
  duplicate.
- A session counts as uploaded only when the server returns the same ID and file
  checksum. Local copies are never deleted by the uploader.
- Uploading is off until you sign in.
- Proposal: upload your own car's rows plus lap summaries for the other cars, and
  keep the full 22-car file local. In a test with made-up data, 400,000 rows came
  to 63 MB for all cars and 4.6 MB for the player only.

**Stage 5, corner analysis.** Rules, not ML. Corners are found from the speed and
steering traces, then measured the same way on every lap.

**Stage 6, ML.** Starts only when there are enough recorded laps to test on laps
the model has not seen. If it cannot beat sorting by time lost, we keep the sort.

---

# Part 2: Stages 1 and 2 in detail

## Stage 1: New recorder and code split

### How data moves

```
F1 25 --UDP--> receiver --> frame builder --+--> live feed --WebSocket--> dashboard
                                            |
                                            +--> recorder --> recording_<time>.db
                                                                    |
                                                          (session ends)
                                                                    v
                                              converter --> saved_<time>.parquet
                                                                    |
                                                   lap review, replay, later uploads
```

The live feed and the recorder do not know about each other. If recording fails,
the dashboard keeps running and says so.

### Layout

```
server.py               starts the app (same command as today)
replay.py               starts a replay (same command as today)
capture.py              records and replays raw packets
f1telemetry/
  packets.py            raw bytes to values, nothing else
  receiver.py           UDP socket and frame builder
  recorder.py           SQLite writer, start and end of recordings
  converter.py          SQLite to Parquet, runs as its own process
  recordings.py         lists recordings and loads them, from either format
  live.py               current state and WebSocket feed
  web.py                pages and the lap review API
  startup.py            port checks and clean shutdown
  analysis/
    laps.py             lap times, sectors, lockups
    sectors.py          purple and yellow colouring
static/                 unchanged apart from the recording status
tests/
requirements.txt
```

`packets.py` and `analysis/` never touch the network or disk, so they can be
tested directly, and the stage 4 server can reuse `analysis/`.

### Frame builder

Today a row is written whenever a lap packet arrives, using whatever speed and
position came last. Those can belong to the previous frame, which at 20 Hz and
290 km/h is about 4 metres of error.

- Packets are grouped by the game's overall frame number. A row is written when
  the next frame starts.
- Slower packets, such as fuel, tyres and weather, carry their last value forward.
- A packet up to 30 frames behind is late, so it is dropped and counted. A bigger
  jump back is treated as the game rewinding, and recording carries on.

### Recorder

- One SQLite file per recording, owned by one thread. Nothing else writes to it.
- It saves once a second or every 600 rows, whichever comes first.
- It uses write-ahead logging, so an app crash loses only what was not yet saved.
  A power cut can lose slightly more but does not corrupt the file.
- It keeps every column recorded today and adds three: `gameTime`, `frameId` and
  `overallFrameId`. `sessionTime` still means seconds since recording began.
- The file also holds the recording's permanent ID, the game's session ID (stored
  as text, because it is too large for a SQLite number) and its start time.
- The existing rule of skipping a car that has moved less than 2 metres stays.

**A recording starts** when a car is on track and nothing is being recorded, or
when the game's session ID changes.

**A recording ends** when:

- the game's session ID changes,
- the game's clock jumps back to the start (a restart),
- you press Save (driving on starts a new recording),
- no car has moved for 10 minutes, or
- the app shuts down.

This replaces the rule that saves after 8 idle seconds, which splits one session
in two if you pause. Waiting costs nothing, because lap review can open a
recording that is still running.

### Converter

- Runs as a separate process. In a test with 400,000 made-up rows, converting
  inside the app delayed it by more than one 60 Hz frame 20 times. A separate
  process never did, and took about 2.4 seconds.
- Reads in batches, so memory use does not grow with the session.
- Writes to a temporary name, checks the row count, renames it to
  `saved_<time>.parquet`, and only then deletes the SQLite file.
- If it fails, the SQLite file stays and the dashboard shows the error. Anything
  left over is converted the next time the server starts.

### Reading recordings

Lap review and replay both load through `recordings.py`, which opens a running
SQLite recording, a new Parquet file or an old one. If both formats exist for the
same recording, the finished Parquet file is used.

Driving undone by a flashback is removed when laps are calculated: a row is
dropped if a row recorded after it has the same or a lower frame number. The raw
rows are kept. Old files have no frame numbers, so they load as they are.

### Live feed

The dashboard message keeps its current format and rate. One field is added for
recording status: recording, saving, saved or failed. A failure shows a warning
that stays on screen.

### Startup and shutdown

Checking the current code turned up two problems to fix here:

- **Startup can close your browser.** It force-stops every process connected to
  our ports, which includes a browser with the dashboard open. The new check only
  looks at programs listening on the ports, and only stops our own server or
  replay. For anything else it prints the program's name and exits.
- **Restarting skips the save.** Being stopped by a new instance ends the app
  without running its save-on-exit code. Both Ctrl-C and a normal stop request
  will now close the recording first.

On shutdown the recording is closed, then converted. If conversion is cut short,
nothing is lost and the next start finishes it. A new instance waits up to 15
seconds before forcing the old one to stop.

### Install

The README's `pip3 install` command is refused by Homebrew's Python on this Mac.
Stage 1 adds `requirements.txt` and changes the README to use a virtual
environment.

### Disk space

With made-up data, 400,000 rows took 109 MB in SQLite and 63 MB in Parquet. An
hour-long 22-car race is roughly five times that. Time Trials are far smaller.
Nothing is deleted automatically.

### What we assume until the test drive

Each guess has a fallback, so a wrong one does not lose data.

| Assumption | If it is wrong |
|---|---|
| A restart gives a new session ID | The clock jumping back to the start also ends the recording |
| The overall frame number never goes back | A big jump back is accepted, not dropped as late |
| Pauses last under 10 minutes | The session is split in two, and both parts are kept |
| All packets for a moment share a frame number | Rows fall back to the last known values, as today |

### Tests

These run on made-up packets. The real clip joins them in stage 2.

- Packet decoding, against hand-built packets.
- Frame builder: late packets, missing packets, a flashback, a session change.
- Recorder: a forced kill mid-session, then a restart that recovers it.
- Recorder: save time at 400,000 rows is close to save time at 20,000.
- Converter: the same rows come out as went in, and a failure keeps the original.
- Lap times: the same lap gives the same numbers live, in replay and in review.
- Old `saved_*.parquet` files still open.
- Startup leaves unrelated programs alone, including a connected browser.
- Capture tool: a made-up session recorded and played back gives the same rows.

### Build order

Each step leaves the app working.

1. Tests around today's decoding and lap calculations, using made-up packets.
2. Split the code with no change in behaviour.
3. Fix startup and shutdown.
4. Add the frame builder.
5. Add the recorder and converter, and point lap review and replay at them.
6. Add the capture tool.
7. Remove the old logger and update the README.

## Stage 2: Real-game test

This is the last step before lap comparison starts. The tool for it is built in
stage 1: `capture.py`, which replaces `main.py`. It does two things:

- `capture.py record` saves every raw packet, with its arrival time, to a
  compressed file in `captures/`.
- `capture.py play <file>` sends those packets back to the app at the original
  pace, as if the game were running.

One drive can then be replayed through the app as often as needed. It saves every
packet type, including ones we do not decode yet, so later stages can use it.

**What to drive**, with the game set to 60 Hz and the 2025 format:

1. Time Trial, three laps. Lock a wheel on purpose once, pause for 30 seconds
   once, and restart the session once.
2. A short offline race against AI cars. Use one flashback, finish the race, and
   go through to the results screen.

**What it must answer:**

| Question | Why it matters |
|---|---|
| Do our decoded speeds, laps and sectors match the screen? | Everything else depends on it |
| Does the session ID change on a restart? | Decides when a new recording starts |
| Do packets keep coming while paused? | Decides how the idle rule works |
| What do the frame numbers do on a flashback? | Decides how undone driving is removed |
| Is the final lap of a race reported? | Today a lap only gets a time once the next lap starts |
| Does the lockup threshold (-0.20) match real lockups? | It is a guess so far |

A short clip is kept in the repo for automated tests. It comes from an offline
session, with the packet that carries driver names removed. Full captures are
ignored by git.
---

# Approaches considered

**Overall**

| Option | Trade-off |
|---|---|
| **Split the current app into parts and replace the recorder (chosen)** | Keeps everything that works and fixes the real problems. Takes a careful split. |
| Replace only the recorder | Quickest, but lap comparison would land in an already crowded file. |
| Rewrite on a web framework with a database server | Closer to the cloud version, but throws away working code and adds things to install and run. |

**Where recordings live**

| Option | Trade-off |
|---|---|
| **One SQLite file per recording, then Parquet (chosen)** | Easy crash recovery, and finished files work as they do today. Two formats, hidden behind one loader. |
| One SQLite database for everything | One format, but it grows by hundreds of MB per race and one damaged file puts all history at risk. |
| Many small Parquet pieces, joined at the end | One format, but recovering a half-written session is harder. |

# Left to the builder

Exact function names, thread and queue details, the wording of dashboard
messages, the capture file format, and how the test packets are generated.
