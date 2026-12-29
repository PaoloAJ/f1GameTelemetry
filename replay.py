"""Replay a logged session into the live dashboard.

Reads a session Parquet (written by logger.py) and re-feeds the player's
frames through the SAME state + sector-coloring machinery the live server
uses, broadcasting over WebSocket. Open the dashboard and it plays back the
race on the existing gauges, map, traces, and purple/green/yellow sectors.

Usage:
    python3 replay.py                         # replays the most recent session
    python3 replay.py logs/session_X.parquet  # replays a specific file

Then open http://localhost:8000.

Playback controls (play/pause/seek/speed) are sent from the dashboard over
the same WebSocket as small JSON command messages.
"""

import asyncio
import glob
import json
import os
import sys
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

import pandas as pd
import websockets

import server  # reuse State, sector logic, ports, http serving

WS_PORT = server.WS_PORT
HTTP_PORT = server.HTTP_PORT

# Map logged column names back to the live state field names. The logger
# expands wheel arrays into RL/RR/FL/FR columns; the dashboard wants arrays.
WHEEL_GROUPS = {
    "tyreSurfaceTemps": ["tyreSurfTemp_RL", "tyreSurfTemp_RR", "tyreSurfTemp_FL", "tyreSurfTemp_FR"],
    "tyreInnerTemps": ["tyreInnerTemp_RL", "tyreInnerTemp_RR", "tyreInnerTemp_FL", "tyreInnerTemp_FR"],
    "tyrePressures": ["tyrePressure_RL", "tyrePressure_RR", "tyrePressure_FL", "tyrePressure_FR"],
    "brakeTemps": ["brakeTemp_RL", "brakeTemp_RR", "brakeTemp_FL", "brakeTemp_FR"],
    "wheelSpeed": ["wheelSpeed_RL", "wheelSpeed_RR", "wheelSpeed_FL", "wheelSpeed_FR"],
    "wheelSlipRatio": ["wheelSlip_RL", "wheelSlip_RR", "wheelSlip_FL", "wheelSlip_FR"],
    "lockups": ["lockup_RL", "lockup_RR", "lockup_FL", "lockup_FR"],
}


def latest_session():
    log_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "logs")
    # Saved (finalized) sessions are named saved_*; an in-progress one is
    # session_*. Prefer the newest file of either kind, sorted by timestamp.
    files = sorted(
        glob.glob(os.path.join(log_dir, "saved_*.parquet"))
        + glob.glob(os.path.join(log_dir, "session_*.parquet")),
        key=os.path.getmtime,
    )
    if not files:
        sys.exit("No session logs found in logs/. Drive a session first.")
    return files[-1]


def load_player_frames(path):
    """Return the player's frames as a list of dicts, in time order."""
    df = pd.read_parquet(path)
    if "isPlayer" in df.columns:
        df = df[df["isPlayer"]].copy()
    df = df.sort_values("sessionTime").reset_index(drop=True)
    return df


# ---------------------------------------------------------------------------
# Playback engine
# ---------------------------------------------------------------------------

class Replay:
    def __init__(self, df):
        self.df = df
        self.n = len(df)
        self.i = 0
        self.playing = True
        self.speed = 1.0
        self.t0 = float(df["sessionTime"].iloc[0])
        self.duration = float(df["sessionTime"].iloc[-1]) - self.t0

    def seek_fraction(self, frac):
        target_t = self.t0 + frac * self.duration
        # find nearest frame index by sessionTime
        self.i = int((self.df["sessionTime"] - target_t).abs().idxmin())
        # replaying a seek means re-deriving sector bests from scratch up to
        # here would be ideal; for simplicity reset bests so colors recompute
        # forward from the seek point.
        server.reset_sector_state()

    def row_to_state(self, row):
        """Convert a logged row into a live-state update and run it through the
        same sector/lockup logic the server uses."""
        upd = {}
        for col in server.State().data:
            if col in row and col not in WHEEL_GROUPS:
                v = row[col]
                if pd.notna(v):
                    upd[col] = v.item() if hasattr(v, "item") else v
        for arr_name, cols in WHEEL_GROUPS.items():
            vals = []
            for c in cols:
                v = row.get(c)
                vals.append((v.item() if hasattr(v, "item") else v)
                            if pd.notna(v) else 0)
            upd[arr_name] = vals
        server.state.update(upd)
        # Run the same sector derivation/coloring on this frame.
        server.update_sector3({
            "currentLapNum": int(row.get("currentLapNum", 0) or 0),
            "sector1TimeMS": int(row.get("sector1TimeMS", 0) or 0),
            "sector2TimeMS": int(row.get("sector2TimeMS", 0) or 0),
            "lastLapTimeMS": int(row.get("lastLapTimeMS", 0) or 0),
        })


replay = None


def publish_meta():
    """Refresh replay meta on the broadcast state. Always reflects the current
    frame and play/pause/speed, so the scrubber stays live even while paused."""
    if replay is None:
        return
    i = min(replay.i, replay.n - 1)
    row = replay.df.iloc[i]
    server.state.data["replay"] = {
        "playing": replay.playing,
        "speed": replay.speed,
        "index": int(replay.i),
        "total": int(replay.n),
        "fraction": (float(row["sessionTime"]) - replay.t0) / (replay.duration or 1),
        "totalDuration": replay.duration,
    }
    server.state.data["connected"] = True


async def player_loop():
    """Advance through frames at sessionTime cadence, scaled by speed."""
    global replay
    while True:
        if replay is None or not replay.playing or replay.i >= replay.n:
            # Paused / finished: keep meta fresh so pause state is visible and
            # a seek made while paused is reflected, but don't advance.
            if replay is not None:
                if replay.i < replay.n:
                    replay.row_to_state(replay.df.iloc[replay.i])
                publish_meta()
            await asyncio.sleep(0.05)
            continue
        row = replay.df.iloc[replay.i]
        replay.row_to_state(row)
        publish_meta()

        # sleep until the next frame's timestamp (scaled by speed)
        nxt = replay.i + 1
        if nxt < replay.n:
            dt = float(replay.df["sessionTime"].iloc[nxt]) - float(row["sessionTime"])
            dt = max(0.0, min(dt, 1.0)) / max(replay.speed, 0.01)
        else:
            dt = 0.1
        replay.i = nxt
        await asyncio.sleep(dt)


async def ws_handler(websocket):
    server.clients.add(websocket)
    try:
        async for msg in websocket:
            # Dashboard -> replay control commands.
            try:
                cmd = json.loads(msg)
            except ValueError:
                continue
            if replay is None:
                continue
            action = cmd.get("cmd")
            if action == "play":
                replay.playing = True
            elif action == "pause":
                replay.playing = False
            elif action == "speed":
                replay.speed = float(cmd.get("value", 1.0))
            elif action == "seek":
                replay.seek_fraction(float(cmd.get("value", 0.0)))
    finally:
        server.clients.discard(websocket)


async def broadcaster():
    while True:
        await asyncio.sleep(1 / 30)
        if not server.clients:
            continue
        msg = json.dumps(server.state.data)
        dead = set()
        for c in server.clients:
            try:
                await c.send(msg)
            except Exception:
                dead.add(c)
        server.clients.difference_update(dead)


def serve_http():
    static_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
    handler = partial(SimpleHTTPRequestHandler, directory=static_dir)
    ThreadingHTTPServer.allow_reuse_address = True
    httpd = ThreadingHTTPServer(("0.0.0.0", HTTP_PORT), handler)
    print(f"[http]  dashboard at http://localhost:{HTTP_PORT}")
    httpd.serve_forever()


async def main():
    global replay
    path = sys.argv[1] if len(sys.argv) > 1 else latest_session()
    df = load_player_frames(path)
    if df.empty:
        sys.exit(f"No player frames in {path}")
    print(f"[replay] {os.path.basename(path)}  "
          f"{len(df)} frames  {df['sessionTime'].iloc[-1]:.0f}s")
    server.reset_sector_state()
    replay = Replay(df)

    threading.Thread(target=serve_http, daemon=True).start()
    print(f"[ws]    websocket on ws://localhost:{WS_PORT}")
    async with websockets.serve(ws_handler, "0.0.0.0", WS_PORT):
        await asyncio.gather(player_loop(), broadcaster())


if __name__ == "__main__":
    server.kill_previous_instance()
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\nbye")
