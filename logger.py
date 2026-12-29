"""Per-session telemetry logger.

Persists every decoded frame for ALL cars to a single Parquet file per
session, so AI cars can later serve as reference / ideal laps.

Each row is one car at one instant, keyed by (carIndex, currentLapNum,
lapDistance) — keying by lapDistance (not time) is what lets two laps be
aligned spatially during analysis ("at 1200 m into the lap, compare...").

The server calls `SessionLogger.on_frame(allcars)` on each LapData packet
(~the configured send rate). Frames are buffered in memory and flushed to
disk periodically and on shutdown.

Output: logs/session_<UTC timestamp>.parquet
"""

import os
import time
from datetime import datetime, timezone

import pandas as pd

# Columns we persist per car per frame. Anything missing on a given car
# (e.g. MotionEx fields on AI cars) is written as None.
SCALAR_COLS = [
    # identity / keys
    "carIndex", "isPlayer", "sessionTime",
    "currentLapNum", "lapDistance", "totalDistance",
    # lap / position
    "carPosition", "sector", "currentLapInvalid",
    "lastLapTimeMS", "currentLapTimeMS",
    "sector1TimeMS", "sector2TimeMS", "pitStatus", "penalties",
    # driving
    "speed", "throttle", "brake", "steer", "gear", "rpm", "drs",
    # position on track (the "line")
    "worldPositionX", "worldPositionZ", "yaw",
    "gForceLateral", "gForceLongitudinal",
    # status
    "frontBrakeBias", "fuelInTank", "fuelRemainingLaps",
    "actualTyreCompound", "visualTyreCompound", "tyresAgeLaps",
    "ersStoreEnergy", "ersDeployMode",
]

# Per-wheel arrays expanded into RL/RR/FL/FR columns.
WHEEL_COLS = {
    "tyreSurfaceTemps": ["tyreSurfTemp", 4],
    "tyreInnerTemps": ["tyreInnerTemp", 4],
    "tyrePressures": ["tyrePressure", 4],
    "brakeTemps": ["brakeTemp", 4],
    "wheelSpeed": ["wheelSpeed", 4],
    "wheelSlipRatio": ["wheelSlip", 4],
    "lockups": ["lockup", 4],
}
WHEEL_SUFFIX = ["RL", "RR", "FL", "FR"]

# Session-level fields copied onto every row (cheap, makes analysis simple).
SESSION_COLS = ["trackId", "trackLength", "weather",
                "trackTemperature", "airTemperature", "sessionType"]


class SessionLogger:
    def __init__(self, out_dir="logs", flush_every=600, min_move=2.0):
        self.out_dir = os.path.join(
            os.path.dirname(os.path.abspath(__file__)), out_dir)
        os.makedirs(self.out_dir, exist_ok=True)
        self.flush_every = flush_every      # flush after this many frames
        self.min_move = min_move            # skip a car if it hasn't moved (m)
        self._begin_session()

    def _begin_session(self):
        """Start a fresh working session file. A session runs until it is
        finalized (saved) — manually or by auto-detected end — at which point a
        new one begins. The working file is named session_<ts>.parquet; on
        finalize it is renamed to saved_<ts>.parquet."""
        # Include milliseconds so two sessions in the same second don't collide.
        ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f")[:-3]
        self.path = os.path.join(self.out_dir, f"session_{ts}.parquet")
        self.buffer = []
        self._last_dist = {}                # carIndex -> last logged totalDistance
        self._wrote_header = False
        self.rows_written = 0
        self.start = time.time()
        print(f"[log]   new session -> {os.path.basename(self.path)}")

    def on_frame(self, allcars):
        """Append one row per car that has moved since its last logged frame."""
        sess = allcars.session or {}
        sess_vals = {c: sess.get(c) for c in SESSION_COLS}
        player = allcars.player_idx
        t = time.time() - self.start

        for idx in range(len(allcars.cars)):
            car = allcars.cars[idx]
            if not car:
                continue  # no data for this car yet

            # Skip stationary / not-yet-on-track cars to keep the log lean.
            dist = car.get("totalDistance", 0.0)
            last = self._last_dist.get(idx)
            if last is not None and abs(dist - last) < self.min_move:
                continue
            self._last_dist[idx] = dist

            row = {c: car.get(c) for c in SCALAR_COLS}
            row["carIndex"] = idx
            row["isPlayer"] = (idx == player)
            row["sessionTime"] = round(t, 3)
            row.update(sess_vals)

            for src, (name, n) in WHEEL_COLS.items():
                vals = car.get(src)
                for w in range(n):
                    row[f"{name}_{WHEEL_SUFFIX[w]}"] = (
                        vals[w] if vals is not None and w < len(vals) else None)

            self.buffer.append(row)

        if len(self.buffer) >= self.flush_every:
            self.flush()

    def flush(self):
        if not self.buffer:
            return
        df = pd.DataFrame(self.buffer)
        # Append by rewriting: read existing, concat, write. Sessions are
        # modest in size; this keeps a single clean file per session.
        if self._wrote_header and os.path.exists(self.path):
            old = pd.read_parquet(self.path)
            df = pd.concat([old, df], ignore_index=True)
        df.to_parquet(self.path, index=False)
        self.rows_written = len(df)
        self._wrote_header = True
        self.buffer.clear()

    def finalize_session(self, reason="manual"):
        """Save the current session: flush, rename to saved_<ts>.parquet, and
        start a fresh working session. Returns a dict describing the result
        (for the dashboard to confirm), or None if there was nothing to save."""
        self.flush()
        if not self.rows_written or not os.path.exists(self.path):
            print(f"[log]   nothing to save ({reason}) — no telemetry captured")
            return None

        saved_path = os.path.join(
            self.out_dir, "saved_" + os.path.basename(self.path).split("session_", 1)[-1])
        os.replace(self.path, saved_path)
        rows = self.rows_written
        print(f"[log]   session saved ({reason}): "
              f"{rows} rows -> {os.path.basename(saved_path)}")

        result = {"file": os.path.basename(saved_path), "rows": rows, "reason": reason}
        self._begin_session()   # next time trial is a separate session
        return result

    def close(self):
        # On shutdown, finalize whatever is in progress so it isn't lost.
        return self.finalize_session(reason="shutdown")
