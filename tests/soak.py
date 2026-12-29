"""A race-sized load test. Run by hand, it takes a little over a minute:

    .venv/bin/python tests/soak.py [seconds]

Sends 22 cars at 60 frames a second into a recording that already holds 400,000
rows, while a dashboard is connected and lap review is opened every 5 seconds.
"""

import asyncio
import json
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pyarrow.parquet as pq  # noqa: E402
import websockets  # noqa: E402

import fake_game as game  # noqa: E402
from running import App, send, wait_until  # noqa: E402

ROWS_BEFORE = 400_000


def drive_in_real_time(port, seconds):
    start = time.monotonic()
    for n, moment in enumerate(game.drive(seconds * 60 // 150, first_frame=1000)):
        send(port, [moment], pause=max(0, start + n / 60 - time.monotonic()))


def fill(folder):
    """Make the running recording as big as a race already under way."""
    [path] = folder.glob("recording_*.db")
    db = sqlite3.connect(path, timeout=30)
    rows = 0
    while rows < ROWS_BEFORE:
        with db:
            db.execute("insert into frames select * from frames limit ?", (ROWS_BEFORE,))
        [[rows]] = db.execute("select count(*) from frames")
    db.close()
    return rows


async def watch(app, until):
    """Times between dashboard updates."""
    gaps, last = [], None
    async with websockets.connect(f"ws://127.0.0.1:{app.ws}") as w:
        while not until():
            json.loads(await w.recv())
            now = time.perf_counter()
            if last is not None:
                gaps.append(now - last)
            last = now
    return gaps


def main():
    seconds = int(sys.argv[1]) if len(sys.argv) > 1 else 60
    with tempfile.TemporaryDirectory() as folder, App(folder) as app:
        folder = Path(folder)
        app.send(game.drive(2))
        app.talk(until=lambda m: m["recording"] and m["recording"]["rows"] == 299 * 22)
        print(f"recording holds {fill(folder):,} rows, driving for {seconds} seconds")

        driver = subprocess.Popen([sys.executable, __file__, "drive", str(app.udp), str(seconds)])
        opened = []

        def review():
            while driver.poll() is None:
                start = time.perf_counter()
                name = app.get("/api/sessions")[0]["file"]
                app.get(f"/api/laps?file={name}")
                opened.append(time.perf_counter() - start)
                time.sleep(5)
        threading.Thread(target=review, daemon=True).start()
        gaps = asyncio.run(watch(app, lambda: driver.poll() is not None))

        sent = seconds * 60 // 150 * 150
        # Save only once the last moment has landed, or it starts the next recording.
        app.talk(until=lambda m: m["totalDistance"] == sent * 7 - 7)
        app.talk({"cmd": "save"}, until=lambda m: m["savedNotice"], seconds=60)
        [saved] = folder.glob("saved_*.parquet")
        got = pq.read_table(saved, columns=["overallFrameId", "carIndex"],
                            filters=[("overallFrameId", ">=", 1000)]).num_rows
        app.stop()
        late = [line for line in app.output().splitlines() if "too late" in line]

    lost = sent * 22 - got
    gaps.sort()
    print(f"dashboard updates: longest gap {gaps[-1] * 1000:.0f} ms, "
          f"99% under {gaps[int(len(gaps) * 0.99)] * 1000:.0f} ms, {len(gaps):,} updates")
    print(f"lap review opened {len(opened)} times, slowest {max(opened):.2f} s")
    print(f"rows: {sent * 22:,} sent, {lost:,} lost. Late packets: {late or 'none'}")
    ok = gaps[-1] < 0.1 and lost == 0 and not late
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    if sys.argv[1:2] == ["drive"]:
        drive_in_real_time(int(sys.argv[2]), int(sys.argv[3]))
    else:
        sys.exit(main())
